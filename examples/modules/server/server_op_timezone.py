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
``timedatectl``. ``provision_localtime`` therefore drives its own ``run``
over the same inventory before the plan below is taken, and its deploy
yields the link only on the Alpine host -- the systemd hosts yield no
request at all, because linking ``/etc/localtime`` behind ``timedatectl``'s
back is the silent edit the operation refuses. Both branches read the
static ``host.family``, and neither is a ``when`` guard: every host gets the
one timezone request.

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

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_op_timezone.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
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
    op,
    run,
    server,
    validate_inventory,
)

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


async def provision_localtime(inventory: list[dict[str, Any]]) -> None:
    """Put the zone in place where no ``timedatectl`` will do it.

    A prerequisite barrier awaited before the timezone deploy is prepared:
    ``run`` drives ``link_localtime`` over the default
    ``Host.from_inventory`` factory and closes its own hosts, so the Alpine
    host's ``Timezone`` fact answers ``Europe/Amsterdam`` by the time the
    example takes its plan. It prints nothing and returns nothing -- the
    caller owns the output -- and an unreachable host or a rejected
    elevation raises just as it does in any deploy.
    """
    await run(inventory, link_localtime)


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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Pre-satisfy the family that has no timedatectl, as its own barrier:
        # prepare reads pre-deployment state, so the link must already exist
        # when the timezone request below is materialized.
        print(f"\n== Linking {LOCALTIME_PATH} on the non-systemd host ==")
        await provision_localtime(inventory)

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
        # The provisioning link above is what keeps the Alpine demo host out
        # of this branch; the prepare phase aborts before anything is sent,
        # and the message names the host and the missing prerequisite.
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