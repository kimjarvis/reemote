# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set the system timezone on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.timezone`` operation, baseline ``server.timezone`` parity for
the system timezone: the deploy ensures every host is on
``Europe/Amsterdam`` (the baseline's documented example), elevated because
``timedatectl`` needs root.

The operation is idempotent: it reads the ``Timezone`` fact
(``readlink -f /etc/localtime``) and yields a command only where the
current zone differs from the request, so a host already on the right zone
plans no change and a second run is a no-op everywhere. It is supported on
**systemd systems only**: when a change is needed the ``Which`` fact probes
``timedatectl``, and the command it yields -- ``timedatectl set-timezone``
-- also persists the zone across reboots. A host without ``timedatectl``
raises ``OperationError`` during the prepare phase, before anything is
sent; the baseline's non-systemd fallback (symlinking ``/etc/localtime``)
is deliberately dropped, so there is no silent edit behind systemd's back.

The Alpine demo host is exactly that case: it runs OpenRC, has no
``timedatectl`` and starts with no ``/etc/localtime`` at all, so its
``Timezone`` fact reads empty. Rather than guarding the host away, the
example performs the fallback the operation refuses, with the family's own
primitive: a ``files.link`` request points ``/etc/localtime`` at
``/usr/share/zoneinfo/Europe/Amsterdam`` -- the same ``ln -s`` an Alpine
administrator runs by hand -- and the ``server.timezone`` request that
follows then reads the zone off that link and reports ``timezone is set``.

That link has to land *before* the timezone deploy is prepared, so it is a
barrier of its own: ``run`` materializes every request of a deploy against
pre-deployment state (prepare reads the facts, apply only sends what
prepare said was needed), so a link and a timezone request in one generator
would still have the timezone read the empty fact and go probing for
``timedatectl``. ``main`` therefore drives its own ``run`` over the same
inventory before the plan below is taken, and ``link_localtime`` yields the
link only on the Alpine host -- the systemd hosts yield no request at all,
because linking ``/etc/localtime`` behind ``timedatectl``'s back is the
silent edit the operation refuses. Both branches read the static
``host.family``, and neither is a ``when`` guard: every host gets the one
timezone request.

No supporting software is provisioned: ``timedatectl`` is part of every
systemd system and the Alpine image ships the zoneinfo tree, so this example
runs without ``provision_server.py``.

Every failure mode of the run -- an unreachable host, a rejected elevation,
a ``timedatectl`` that exits non-zero (an unknown zone, for instance), or a
host that still needs a change without the tool -- reaches ``main`` as a
typed error whose message already names the host, so ``main`` catches them
and prints one line each instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, resolves ``/etc/localtime`` and probes
``command -v timedatectl`` for real, and sets the zone with the family's own
escalator where needed.

No request carries a ``when`` guard, so no step renders as ``[skipped: when
guard ...]`` in its lockstep slot: the zone is system state on every Linux
distribution, and the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` hosts all
get the timezone request. What differs by family is how the end state is
reached (the provisioning link above) and the escalator: ``is_alpine`` reads
the static ``host.family``, and every request elevates with ``sudo`` on the
systemd hosts and with the driver's passwordless ``doas -n`` on the Alpine
one, which ships no ``sudo`` binary at all.

The run is self-restoring: ``main`` snapshots the ``Timezone`` fact before
applying, and a cleanup deploy in a ``finally`` puts each host's original
zone back -- by re-pointing the Alpine ``/etc/localtime`` link (or removing
it when there was none) and by ``server.timezone`` on the systemd hosts.
A systemd host whose pre-run zone was empty cannot be restored through
``timedatectl`` and is left on the example zone. ``--check`` (``-c``) is
read-only: it probes the Alpine link with a dry plan, reports it as missing
when absent instead of creating it, and prints the timezone plan only when
the link already exists; it never runs the cleanup.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_op_timezone.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# The server provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The zone the deploy converges every host onto, and the two paths the
# non-systemd fallback manages: the link the ``Timezone`` fact resolves and
# the zoneinfo tree it points into.
ZONE = "Europe/Amsterdam"
LOCALTIME_PATH = "/etc/localtime"
ZONEINFO_DIR = "/usr/share/zoneinfo"


def is_alpine(host: Host) -> bool:
    """Whether the host manages its zone by hand rather than via systemd.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but two choices:
    the Alpine demo host has no ``timedatectl``, so its zone is set by
    symlinking ``/etc/localtime`` first, and it has no ``sudo`` binary, so
    its elevated commands ride the driver's passwordless ``doas -n`` while
    the Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def link_localtime(host: Host) -> Generator[OperationRequest]:
    """Point ``/etc/localtime`` into the zoneinfo tree, on the Alpine host.

    This is the fallback ``server.timezone`` deliberately drops, performed
    with the family's own primitive instead of behind systemd's back: an
    Alpine administrator sets the zone with ``ln -sf
    /usr/share/zoneinfo/Europe/Amsterdam /etc/localtime``, and this request
    is that command. ``files.link`` is idempotent on the ``Link`` fact, so a
    host already carrying the link plans no change.

    The systemd hosts yield no request here -- their ``/etc/localtime``
    belongs to ``timedatectl``, which is what the deploy below runs. The
    branch reads the static ``host.family`` (never a fact, so both phases
    decide alike) and is not a ``when`` guard: skipping this request on the
    Alpine host would leave it with no zone at all.
    """
    doas = is_alpine(host)
    if not doas:
        return
    yield op(
        files.link,
        name="Link /etc/localtime into the zoneinfo tree",
        path=LOCALTIME_PATH,
        target=f"{ZONEINFO_DIR}/{ZONE}",
        sudo=not doas,
        doas=doas,
    )


async def _read_timezones(
    inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """One unprivileged ``Timezone`` snapshot over every inventory host.

    The mapping records each host's pre-run zone (empty where
    ``/etc/localtime`` is absent), so the cleanup deploy can restore it. Every
    connection opened here is closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return await gather_fact(hosts, server.Timezone)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: restore each host's pre-run timezone.

    *snapshot* maps each host name to the zone it answered before the run.
    The Alpine host gets its ``/etc/localtime`` link re-pointed (or removed
    when it had none); a systemd host gets ``server.timezone`` with its
    original zone when that zone was non-empty and differs from ``ZONE``.
    Both phases look the host up in the frozen mapping, so the sequence is
    deterministic, and a run that already restored the zone is a no-op.
    """

    def cleanup_timezone(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        original = snapshot.get(host.name, "")
        if doas:
            if original == ZONE:
                return
            if original:
                yield op(
                    files.link,
                    name="Restore the /etc/localtime link",
                    path=LOCALTIME_PATH,
                    target=f"{ZONEINFO_DIR}/{original}",
                    sudo=not doas,
                    doas=doas,
                )
            else:
                yield op(
                    files.link,
                    name="Remove the example /etc/localtime link",
                    path=LOCALTIME_PATH,
                    present=False,
                    sudo=not doas,
                    doas=doas,
                )
        elif original and original != ZONE:
            yield op(
                server.timezone,
                name="Restore the original timezone",
                timezone=original,
                sudo=not doas,
                doas=doas,
            )

    return cleanup_timezone


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the system timezone, on every family.

    Exactly one request per host, always the same name, so the sequence is
    identical in the prepare and apply phases. On the Alpine host the
    provisioning barrier has already written the end state: the operation
    reads the zone off ``/etc/localtime``, reports ``timezone is set`` and
    yields no command -- it never looks for the ``timedatectl`` that host
    does not have. The Ubuntu and RedHat hosts either already match (a
    no-op on a second run) or really do run ``timedatectl set-timezone``.
    """
    doas = is_alpine(host)
    yield op(
        server.timezone,
        name="Set timezone",
        timezone=ZONE,
        sudo=not doas,
        doas=doas,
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

        if args.check:
            # Read-only preview: the Link and Timezone facts are gathered over
            # SSH, but no link is created and no zone is set. The Alpine link
            # is an example-owned barrier, so report it missing instead of
            # creating it; only a host whose link is already in place gets a
            # scoped timezone plan.
            print("\n== Check (read-only): probing the /etc/localtime link ==")
            link_plans, _, _hosts = await run(inventory, link_localtime, dry=True)
            print("== Link plan (prepare phase, --dry) ==")
            print(format_plan(link_plans))
            missing = [
                host_name
                for host_name, host_plans in link_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nThe /etc/localtime link is absent or wrong on "
                    + ", ".join(missing)
                    + "; skipping the timezone plan (run without --check to create it)."
                )
                return
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        snapshot = await _read_timezones(inventory)
        cleanup = build_cleanup(snapshot)

        ok = False
        try:
            # Pre-satisfy the family that has no timedatectl, as its own
            # barrier: prepare reads pre-deployment state, so the link must
            # already exist when the timezone request below is materialized.
            print(f"\n== Linking {LOCALTIME_PATH} on the non-systemd host ==")
            await run(inventory, link_localtime)

            # --dry: prepare phase only. The timezone and the timedatectl probe
            # are still gathered over SSH (read-only) so the plan reflects each
            # host's real pre-deployment state; nothing is set.
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run: prepare, then apply in lockstep across hosts. Each host
            # gets its zone set where it differs; a second run plans no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore each host's original zone whatever happened above -- the
            # shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Restoring the original timezones ==")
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
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except OperationError as exc:
        # A host needs a zone change but has no timedatectl (not systemd).
        # The link barrier above is what keeps the Alpine demo host out of
        # this branch; the prepare phase aborts before anything is sent, and
        # the message names the host and the missing prerequisite.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``timedatectl set-timezone`` invocation exited non-zero (an
        # unknown zone, for instance). The typed message already names the
        # host, the credential-free command and its stderr, so print just
        # that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())