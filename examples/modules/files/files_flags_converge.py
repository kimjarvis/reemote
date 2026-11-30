# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: converge to a fixed file state (literal no-op on rerun).

This is a *usage* example, not part of the library. Where its sibling
``files_flags.py`` is **self-reversing** (it sets the immutable flag and
clears it again in the same run, so a rerun re-applies the same ``chattr +i``
then ``chattr -i`` cycle), this one is a plain **converge-to-state** deploy:
every request declares a desired end state and never undoes it, so the second
invocation of the exact same script reports *no change on every step*. That is
the literal idempotence guarantee reemote operations are built around, shown
across two different converge dimensions at once:

* ``files.file`` with a fixed ``mode``. It reads the ``File`` fact and yields
  only the gaps: a ``touch`` for the missing file plus a ``chmod`` for the
  requested octal mode (``600`` here, chosen to *differ* from a plain
  ``touch``'s default ``644`` so the first run really does issue the ``chmod``).
  A rerun reads the mode already equal and sends nothing.
* ``files.flags`` with ``present=True`` and **no** restore step. It reads the
  ``FileFlags`` fact (``lsattr -d`` behind the ``FileFlags`` fact) and yields a
  ``chattr +i`` only for the requested letters missing from the current set. A
  rerun finds ``i`` already set and is a no-op.

Both properties hinge on the *fresh per-step fact cache* in the apply phase:
the second run materializes against the state the first run left behind, so
every comparison closes. ``flags`` is a one-letter tuple (never a list) because
request arguments must stay hashable across the two phases, and the mode is an
octal-digit int. ``chattr`` needs ``CAP_LINUX_IMMUTABLE``, so the flags request
carries the family's escalation tool.

Unlike the self-reversing sibling, a real execution of *this* script leaves the
marker behind as it converged it: present, mode ``600`` and immutable. That
residue is exactly the point of a converge deploy -- nothing is undone. To
unwind it by hand, clear the flag first (``chattr -i`` -- an immutable file
cannot be removed even by root until the bit is off) and then remove the file.
The marker lives in ``/tmp``, writable by any login user, so only the ``chattr``
is elevated.

No ``when`` guard is carried here, and the elevation is family-aware: a stock
Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so a
hard-coded ``sudo=True`` would render on the wire and fail there. Each elevated
request instead spreads ``privilege_kwargs(host.family)`` from the table below,
the spelling ``files_ini_option.py`` establishes. The requests' own commands
are family-neutral shell text, so the same deploy runs on every host in the
inventory, and plan and log show a real command (or "no change") in each host's
lockstep slot instead of a ``[skipped: when guard ...]`` line. The inventory is
read from ``inventory.json`` in the current working directory; edit it there to
target your machines.

Run it with::

    uv run python examples/modules/files/files_flags_converge.py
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

# The marker file the desired state is converged onto. Its /tmp location keeps
# the create unprivileged whatever account the inventory logs in as; only the
# chattr is elevated. A distinct path from the self-reversing sibling so the two
# never collide.
MARKER = "/tmp/reemote-flags-converge.txt"

# The octal mode to converge onto. Deliberately *not* 644 (what a bare
# ``touch`` leaves), so the create run genuinely issues a ``chmod`` and a
# rerun's equality check closes. An int is hashable, so it survives op().
DESIRED_MODE = 600

# The immutable attribute letter, as a *tuple* -- op() hashes every argument,
# so a list would be rejected. Validated against the ext2 vocabulary before
# any command is planned.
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
    """Converge the marker to: exists, mode 600, immutable.

    Branch-free and hashable: every request carries the same ``DESIRED_MODE``
    int and ``IMMUTABLE`` tuple in both phases, so the prepare plan and the
    apply log pair step for step. Neither request undoes the other -- this is a
    pure converge deploy, so a second run over the state the first left finds
    nothing to change.
    """
    become = privilege_kwargs(host.family)
    yield op(
        files.file,
        name="Ensure marker with fixed mode",
        path=MARKER,
        mode=DESIRED_MODE,
    )
    yield op(
        files.flags,
        name="Ensure immutable flag",
        path=MARKER,
        flags=IMMUTABLE,
        present=True,
        **become,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # First invocation: --dry plan, then the real apply. Both steps plan a
        # command against a not-yet-existing marker.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run 1 log (apply phase) ==")
        assert report is not None
        print(format_log(report))

        # Second invocation of the SAME deploy: run against the state run 1
        # left behind (fresh per-step fact cache in prepare too). Every step
        # now reads back exactly what it requested, so the plan and the log
        # both report no change -- the literal idempotence this example is
        # demonstrating.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run 2 log (rerun, expect all no-change) ==")
        assert report is not None
        print(format_log(report))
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
