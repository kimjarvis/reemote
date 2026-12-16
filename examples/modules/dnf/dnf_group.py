# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a dnf package group, with group idempotence.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan (``--check`` stops after the plan), and the
   apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to target your
machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``dnf.group`` manages a dnf *package group*: with ``present=True`` (the default)
it installs the group (``dnf group install -y
--setopt=group_package_types=mandatory 'Development Tools'``), and with
``present=False`` it removes it. Removal is dnf 4's *two* commands, picked by
``remove_packages``: ``dnf group remove -y '<name>'`` (the default) erases the
group and the members that came with it, ``dnf group mark remove -y '<name>'``
(``remove_packages=False``) drops only the group record and leaves every package
installed. A group is not a package,
so this is the operation a role needs where ``dnf.packages`` cannot reach: the
geerlingguy.ruby role's ``vars/RedHat.yml`` lists ``"Development Tools"``
alongside plain package names, and its single ``ansible.builtin.yum`` task is
exactly this install -- the compiler set every native-extension gem needs.

The operation is idempotent through the group facts: it reads ``DnfGroups``
(``dnf group list --installed``) and yields no command at all when the name is
already installed, so a converged host reports ``[no change]`` instead of
re-issuing an install ``dnf install`` could not resolve anyway. The name has to
be the one ``dnf group list`` prints -- dnf also accepts a group *id*
(``development-tools``), but the installed listing reports names, so an id would
be re-installed on every run. ``groups`` widens which members the install pulls
in (``mandatory``, ``default``, ``optional`` or ``all``, as one value or a tuple
joined into dnf's comma-separated ``group_package_types``); this example keeps
to the mandatory members -- the parameter's default -- since the role asks for
them too.

The script yields the *same* install request twice to show that idempotence
across the two phases: the prepare phase plans both as changes (the group is not
installed yet, so both compare against the same pre-deployment state), while the
apply phase installs on the first and reports the second as a no-op, because the
fresh per-step fact cache now sees the group the first step installed.

Installing or removing a group writes the rpm database, so every request is
flagged ``sudo=True`` and the driver elevates its ``dnf group`` command. Both
install requests request the default mandatory members with the tuple spelling
``groups=("mandatory",)`` explicitly, exercising the tuple form of the
validated ``groups`` parameter (dnf renders it as
``--setopt=group_package_types=mandatory``). A cleanup pass in a
``finally`` removes the group again with ``present=False`` and the default
``remove_packages=True``, so the shared hosts are restored; the record-only
``remove_packages=False`` direction renders ``dnf group mark remove`` and is
documented here but not used, since it intentionally leaves the packages
behind. dnf 4 accepts no ``--remove-packages`` flag at all (issue #85).

The example assumes ``dnf`` is already present on the RedHat hosts (run the
standalone ``provision_dnf.py --inventory inventory.json --present True``
first -- an explicit no-op on RedHat); it does not provision the software
itself. ``--check`` stops after the dry plan, making no host changes and
running no cleanup.

Every request also carries ``when=is_redhat``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``).
The predicate reads only **static** inventory data -- ``host.family``, set by
the ``"family"`` key of the inventory entry -- and is a stable module-level
function, so the prepare and apply phases reach the same skip decision. The
driver skips a rejected request without materializing it, so on the Alpine
and Ubuntu hosts neither the commands nor the ``DnfGroups`` fact behind them
run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The shared
inventory holds RedHat-family hosts alongside hosts in other families, so the
run visibly installs the group on the RedHat hosts and skips every other one.

Run it with::

    uv run python examples/modules/dnf/dnf_group.py --inventory inventory.json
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
    dnf,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The dnf provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_dnf`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_dnf import inventory_parser

# The group to install, shared by both requests below so they carry identical
# operation kwargs (only the log ``name`` differs), which is what makes the
# second a guaranteed no-op in the apply phase. This is the group the
# geerlingguy.ruby role's RedHat branch installs.
DEVELOPMENT_TOOLS = "Development Tools"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ``dnf`` only
    exists on the RedHat hosts, so the guard keeps the group installs (and
    the ``DnfGroups`` fact they read) off the Alpine and Ubuntu hosts.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the Development Tools group -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_redhat`` guard each request carries, not with an ``if``.
    The first request installs the group; the second carries the same
    arguments and is a guaranteed no-op in the apply phase, because the
    first install is already visible through the fresh per-step fact cache.

    Installing a group writes the rpm database, so both requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        dnf.group,
        name="Install the Development Tools group",
        group=DEVELOPMENT_TOOLS,
        groups=("mandatory",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.group,
        name="Re-install the Development Tools group (no-op)",
        group=DEVELOPMENT_TOOLS,
        groups=("mandatory",),
        sudo=True,
        when=is_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the Development Tools group again, with its packages.

    ``present=False`` with the default ``remove_packages=True`` renders
    ``dnf group remove -y 'Development Tools'`` and is idempotent: an absent
    group yields no command.
    """
    yield op(
        dnf.group,
        name="Remove the Development Tools group",
        group=DEVELOPMENT_TOOLS,
        present=False,
        sudo=True,
        when=is_redhat,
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
        # planned as [skipped: when guard is_redhat] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the group whatever happened above -- the shared hosts must
            # come back as the sweep found them (see cleanup()). A cleanup
            # failure must not replace the run's own error: print it and exit
            # non-zero only when the run itself succeeded.
            print("\n== Cleaning up the Development Tools group ==")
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible. A group name no repo carries fails here, since the
        # operation does not pre-check it against ``DnfAvailableGroups``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
