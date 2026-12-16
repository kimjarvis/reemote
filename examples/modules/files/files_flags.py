# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set and clear an ext2 attribute flag with files.flags.

This is a *usage* example, not part of the library. It shows ``files.flags``
(baseline ``files.flags`` parity, in the developer-chosen Linux adaptation):
the baseline's BSD verb pair -- ``chflags`` reading ``stat -f %Sf`` flag *names*
like ``hidden`` -- does not exist on Linux, so the same set/clear capability
is expressed over ``lsattr -d`` attribute *letters* (read back through the
``FileFlags`` fact) and ``chattr +flag``/``-flag``. Here the ``i`` letter is
the immutable attribute: with it set the file cannot be modified, renamed or
removed even by its owner, until the flag is cleared again.

Two properties shape the script:

* The idempotence is verbatim the baseline's. A set yields only the requested
  letters *missing* from the current set and a clear only those *present*, so
  a request whose flags already match the file reports "already has 'i'
  set"/"clear" and sends nothing. ``flags`` is a tuple of one-letter strings
  (never a list) because request arguments must stay hashable across the two
  phases; each letter is validated against the ext2 vocabulary before it
  reaches the host.
* ``chattr`` needs ``CAP_LINUX_IMMUTABLE``, so every flags request carries
  the family's escalation tool regardless of who owns the file. The deploy is
  deliberately **self-reversing** -- it sets ``i`` and then clears it in the
  same run --
  so a real execution leaves the marker exactly as it found it (not
  permanently immutable). It first creates the marker with ``files.file``
  because an absent path reads no flags, and a ``chattr`` on a missing file
  would fail at apply. A cleanup pass then removes ``/tmp/reemote-flags.txt``
  so the example leaves no residue on the shared host.

The marker lives in ``/tmp``, writable by any login user, so the create is
unprivileged; only the two ``chattr`` steps are elevated. ``files.file`` here is
a prerequisite, not a second demonstration of that operation.

No ``when`` guard is carried here, and the elevation is family-aware: a stock
Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a
hard-coded ``sudo=True`` would render on the wire and fail there. Each elevated
request instead spreads ``privilege_kwargs(host.family)`` from the table below,
the spelling ``files_ini_option.py`` establishes. The requests' own commands
are family-neutral shell text, so the same deploy runs on every host in the
inventory, and plan and log show a real command (or "no change") in each host's
lockstep slot instead of a ``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.file`` and ``files.flags`` and does not provision
anything itself. The inventory path is given by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines. The prepare phase
prints a plan and ``--check`` stops after it without touching any host; a real
run applies the deploy and then removes the marker in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_flags.py --inventory inventory.json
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
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The marker file the attribute is toggled on. Its /tmp location keeps the
# create unprivileged whatever account the inventory logs in as; chattr is
# elevated no matter the owner.
MARKER = "/tmp/reemote-flags.txt"

# The immutable attribute letter, as a *tuple* -- op() hashes every argument,
# so a list would be rejected. Each element is validated against the ext2
# vocabulary (``_LINUX_FLAG_LETTERS``) before any command is planned.
IMMUTABLE = ("i",)


# The escalation tool per OS family: the elevated half needs root, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the marker, set the immutable flag, then clear it again.

    Branch-free and hashable: every request carries the same ``IMMUTABLE``
    tuple in both phases, so the prepare plan and the apply log pair step for
    step. The final clear makes the run self-reversing, so nothing stays
    immutable on the host once the deploy finishes.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.file,
        name="Create marker",
        path=MARKER,
    )
    yield op(
        files.flags,
        name="Set immutable",
        path=MARKER,
        flags=IMMUTABLE,
        present=True,
        **become,
    )
    yield op(
        files.flags,
        name="Clear immutable (restore)",
        path=MARKER,
        flags=IMMUTABLE,
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the marker so the host is left exactly as found."""
    yield op(
        files.file,
        name="Remove marker (cleanup)",
        path=MARKER,
        present=False,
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

        # --dry plan first: the whole sequence computed against the current
        # host state, nothing sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Then the real apply: create, chattr +i, chattr -i. Each step's
            # fresh fact cache sees the previous step's effect, so the clear
            # really does find the flag set (in prepare it reads the not-yet-
            # created file and is planned as a no-op -- the documented
            # prepare-versus-apply difference).
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the example marker ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command. Print
        # that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
