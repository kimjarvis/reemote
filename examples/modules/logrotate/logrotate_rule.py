# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage logrotate drop-in rules from typed parameters.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Writes use ``sudo`` on the Ubuntu and RedHat hosts and ``doas`` on
   the sudo-less Alpine host.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan). A cleanup deploy removes the drop-ins the
   example installed, in a ``finally`` block, so the example is
   *self-restoring*; ``--check`` never runs that cleanup.

``logrotate.rule`` renders one drop-in file from typed parameters, compares it
textually with the current file and installs it only when the content differs.
The first request installs ``/etc/logrotate.d/myapp`` with the full set of
options -- daily rotation, 14 archives, compression with delayed compression,
``missingok``, ``notifempty``, a ``create`` tuple of mode/owner/group,
``sharedscripts``, ``prerotate`` and ``postrotate`` -- and its repeat is a
no-op against the fresh per-step fact cache. The third request installs a
second drop-in ``/etc/logrotate.d/myapp-raw`` with ``validate=False`` and the
opposite boolean options (weekly, 4 archives, no compression, no
``missingok``/``notifempty``/``sharedscripts``), so the unvalidated install
path is exercised too; its repeat is another no-op. It is then removed with
``present=False`` and the removal repeated to show convergence. The cleanup
deploy removes both drop-ins again (the second is already absent), leaving the
host as found for the shared example sweep.

The target paths ``/var/log/myapp/*.log``, ``/var/log/myapp/audit/*.log`` and
``/var/log/myapp-raw/*.log`` are only configuration patterns: the rules are
validated with ``logrotate -d`` and installed, never triggered, so the
application directories and service do not need to exist.

This example assumes logrotate is already provisioned on every host: run the
standalone ``provision_logrotate.py --inventory inventory.json --present True``
first. The module never installs its tool, so this example does not provision
it.

Run it with::

    uv run python examples/modules/logrotate/logrotate_rule.py --inventory inventory.json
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

# The validated drop-in with the full option set. Module-level tuples/strings
# keep the request kwargs hashable and identical across the two phases.
MYAPP_RULE = "/etc/logrotate.d/myapp"
MYAPP_PATHS = ("/var/log/myapp/*.log", "/var/log/myapp/audit/*.log")
MYAPP_PREROTATE = "mkdir -p /var/log/myapp/archive"
MYAPP_POSTROTATE = "systemctl reload myapp.service >/dev/null 2>&1 || true"

# A second drop-in installed with validation disabled and the opposite boolean
# choices, so the unvalidated branch and alternate options are exercised.
RAW_RULE = "/etc/logrotate.d/myapp-raw"
RAW_PATHS = ("/var/log/myapp-raw/*.log",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install two rules, repeat each for convergence, then remove one.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The first pair installs the validated ``myapp`` rule and repeats it
    as a no-op; the second pair installs the unvalidated ``myapp-raw`` rule and
    repeats it as a no-op; the final pair removes ``myapp-raw`` and repeats the
    removal as a no-op. ``cleanup`` removes whatever remains afterwards.
    """
    for label in (
        "Install myapp logrotate rule",
        "Ensure myapp logrotate rule (again)",
    ):
        yield op(
            logrotate.rule,
            name=label,
            paths=MYAPP_PATHS,
            config_file=MYAPP_RULE,
            frequency="daily",
            rotate=14,
            compress=True,
            delaycompress=True,
            missingok=True,
            notifempty=True,
            create=("0640", "root", "root"),
            sharedscripts=True,
            prerotate=MYAPP_PREROTATE,
            postrotate=MYAPP_POSTROTATE,
            sudo=host.family != "Alpine",
            doas=host.family == "Alpine",
        )
    for label in (
        "Install unvalidated myapp-raw rule",
        "Ensure unvalidated myapp-raw rule (again)",
    ):
        yield op(
            logrotate.rule,
            name=label,
            paths=RAW_PATHS,
            config_file=RAW_RULE,
            frequency="weekly",
            rotate=4,
            compress=False,
            delaycompress=False,
            missingok=False,
            notifempty=False,
            sharedscripts=False,
            validate=False,
            sudo=host.family != "Alpine",
            doas=host.family == "Alpine",
        )
    for label in (
        "Remove myapp-raw logrotate rule",
        "Remove myapp-raw logrotate rule (again, no-op)",
    ):
        yield op(
            logrotate.rule,
            name=label,
            paths=RAW_PATHS,
            config_file=RAW_RULE,
            present=False,
            sudo=host.family != "Alpine",
            doas=host.family == "Alpine",
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both drop-ins so the shared host is left as found.

    ``present=False`` removes only the drop-in this example manages and is
    idempotent on the file's existence, so a host where either rule is already
    absent plans no change.
    """
    for label, config_file, paths in (
        ("Remove myapp logrotate rule", MYAPP_RULE, MYAPP_PATHS),
        ("Remove unvalidated myapp-raw rule", RAW_RULE, RAW_PATHS),
    ):
        yield op(
            logrotate.rule,
            name=label,
            paths=paths,
            config_file=config_file,
            present=False,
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

        # --dry: prepare phase only. Facts are gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        ok = False
        try:
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the drop-ins whatever happened above -- the shared host
            # must come back exactly as the sweep found it. A cleanup failure
            # must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example rules ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
