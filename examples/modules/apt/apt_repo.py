# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add an apt repository line by spool-and-install, with fact-based idempotence.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and client
   key), which is exactly what JSON expresses -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError`` naming
   the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan without touching any host).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read
from the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to
target your machines.

The example assumes the module's supporting software is already provisioned with
``provision_apt.py --inventory inventory.json --present True``; it does not
provision it itself. ``--check`` (``-c``) stops after the dry plan without touching
any host.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``apt.repo`` adds (or with ``present=False`` removes) one apt source line,
mirroring the baseline's ``apt.repo``. ``src`` is the full source string -- here
the Canonical partner repository for Ubuntu noble -- and ``filename``
scopes it to ``/etc/apt/sources.list.d/canonical-partner.list`` instead of
the main ``/etc/apt/sources.list``. Unlike the baseline -- whose ``apt.repo``
delegates the edit to ``files.line``, patching the file in place with an
``echo >>`` or a ``sed -i`` -- reemote *rewrites* the managed file through
the spool-and-install pair ``apt.key`` uses: the file's current text is
read with the ``AptSourcesFile`` content fact, a pure transform adds or
deletes the line, the result is scp'd to a ``/tmp`` spool named after the
managed file, and an elevated ``sh -c`` install overlays the protected file
and removes the spool. Because the transform works on the real content, the
file's other lines, comments and blank lines come back exactly as they were
and the baseline's timestamped sed backup -- non-deterministic between the two
phases -- is gone.

``apt.repo`` parses ``src`` and compares it against the ``AptSources``
fact, so a repository already configured in any sources file is a no-op,
and compares the transformed text against the file it manages, so a line
the file already lists is never written twice. The script yields the *same*
add request twice to show that idempotence across the two phases: the
prepare phase plans both as changes (nothing is written yet, so both
compare against the same pre-deployment sources), while the apply phase
installs the line on the first and reports the second as a no-op, because
the fresh per-step fact cache now sees the file the first step wrote. A
third request then removes the line again (``present=False``), so the
example is *self-restoring*: it leaves the host's apt sources as it found
them. That matters because the shared-host example sweep runs every example
over the same hosts -- the Canonical partner archive is unreachable from the
demo Ubuntu host, so leaving it configured makes every later ``apt-get
update`` (the ``apt_update.py`` example) stall on connection timeouts and
emit a warning. The add-then-remove cycle keeps the sweep clean and fast.

The remove request carries ``update_cache=True`` (issue #14): after the line
is deleted, ``apt.repo`` appends an ``apt-get update`` so the index stops
referencing the repository -- Ansible's ``apt_repository`` ``update_cache:
true`` spelling. The refresh is yielded only on a real change and *after*
the install, so the no-op re-add never triggers it. It is deliberately on
the *remove*, not the add: the partner archive is unreachable from the demo
host, so refreshing while it is still configured (an add with
``update_cache=True``) would stall on connection timeouts, whereas
refreshing after it is gone contacts only the reachable archives.
``cache_valid_time`` is accepted for the same Ansible parity but is inert
here -- a sources change always forces the refresh, since a fresh
``AptUpdateStamp`` predates the change.

Writing the apt sources needs root -- the files are root-owned -- so the
requests are flagged ``sudo=True`` and the driver elevates the install
command over SSH; the spool copy always rides scp as the login user,
because transfers never elevate.

Like the other apt examples, every request carries ``when=is_ubuntu``: the
predicate reads only static inventory data (``host.family``) and is a stable
module-level function, so both phases reach the same skip decision. The
driver skips a rejected request without materializing it -- neither the
spool-and-install pair nor the ``AptSources`` and ``AptSourcesFile`` facts
behind it runs on a non-Ubuntu host, whose package manager would never read
the apt sources -- and plan and log render
``[skipped: when guard is_ubuntu]``. The inventory file holds hosts in the
``"Ubuntu"`` family alongside hosts in other families, so each run rewrites the
sources on the Ubuntu hosts and skips every other one.

Run it with::

    uv run python examples/modules/apt/apt_repo.py --inventory inventory.json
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The apt provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apt`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apt import inventory_parser

# The source line to add: the Canonical partner repository for Ubuntu
# noble, managed in its own /etc/apt/sources.list.d/canonical-partner.list.
# Shared by the add requests below so they carry identical operation kwargs
# (only the log ``name`` differs).
PARTNER_REPO = {
    "src": "deb http://archive.canonical.com/ubuntu noble partner",
    "filename": "canonical-partner",
}


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apt itself is the reason for the guard: the
    sources the requests write under ``/etc/apt`` are only read by apt,
    which a non-Ubuntu host does not run, so the driver skips them there.
    """
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Add the partner repo line -- twice, to show idempotence -- then remove it.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request installs the line; the second carries the same
    arguments and is a guaranteed no-op in the apply phase, because the
    first install is already visible through the fresh per-step fact cache.
    The third removes the line again (``present=False``) with
    ``update_cache=True``, so an ``apt-get update`` follows the removal and
    the index stops referencing the repository (issue #14). Removing the
    file's only line leaves it empty, and an emptied managed ``.list`` is
    unlinked rather than rewritten to a 0-byte stub (issue #120) -- it
    leaves the host's sources as found so the shared-host example sweep is
    not polluted -- the partner archive is unreachable from the demo host,
    so a lingering entry would stall the later ``apt_update.py`` step on
    connection timeouts. The refresh rides the remove rather than the add
    for the same reason: updating while the unreachable archive is still
    configured would stall, whereas updating after it is gone contacts only
    reachable archives.

    Writing the root-owned apt sources needs root, so all three requests are
    flagged ``sudo=True`` and the driver elevates their install command over
    SSH.
    """
    yield op(
        apt.repo,
        name="Add the partner repo",
        sudo=True,
        when=is_ubuntu,
        **PARTNER_REPO,
    )
    yield op(
        apt.repo,
        name="Re-add the partner repo (no-op)",
        sudo=True,
        when=is_ubuntu,
        **PARTNER_REPO,
    )
    yield op(
        apt.repo,
        name="Remove the partner repo",
        present=False,
        update_cache=True,
        sudo=True,
        when=is_ubuntu,
        **PARTNER_REPO,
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

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_ubuntu] without materializing it,
        # so its fact is not read on that host either.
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())