# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enable a locale on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.locale`` operation, baseline ``server.locale`` parity for
``/etc/locale.gen``: the deploy ensures every host has its French locale
enabled -- ``fr_FR.UTF-8`` on the glibc hosts, musl's bare ``fr_FR`` on the
Alpine one -- elevated because the definitions file is root-owned and
``locale-gen`` writes the system locale archive.

``server.locale`` is a **spool-and-install** operation, and it replaces the
earlier two-run ``files.edit`` -> ``files.move`` example recipe that used to
live in this file: the fact reads, the line edit, the install and the
regeneration now happen inside one operation, so a single deploy suffices.
In one request it reads the ``Locales`` fact (``locale -a``) and the raw
``/etc/locale.gen`` text, uncomments the locale's definition line on the
controller, scp's the transformed text to a deterministic ``/tmp`` spool
(the transfer rides the login user -- transfers never elevate), installs it
over ``/etc/locale.gen`` with an elevated ``sh -c`` (``chmod 0644``, spool
removed), and finishes with one elevated ``locale-gen``. A request that does
change the file shows the two privilege levels in the log: an unprivileged
``$ scp <locale.gen> -> ...`` line followed by ``$ sudo sh -c '...'`` and
``$ sudo locale-gen`` (``$ doas -n ...`` on the Alpine host).

The operation is idempotent: it plans a change only where the ``Locales``
listing disagrees with the request, so a host with the locale already
generated plans no change and a second run is a no-op everywhere. When the
definition line is already uncommented but the archive has not been
generated yet, the write is skipped and only the ``locale-gen`` step is
planned.

That second shape is the one this example has to accommodate: ``locale-gen``
is Debian's tool, and the definition-line lookup runs *before* the idempotence
gate, so a host with no ``/etc/locale.gen`` raises ``OperationError`` however
converged it is. This example assumes the supporting software is already
present: run the standalone ``provision_server.py --inventory inventory.json
--present True`` first. It puts the French locale data into ``locale -a`` --
the ``locales`` deb on Debian, ``glibc-langpack-fr`` on Enterprise Linux,
``musl-locales`` on Alpine -- and writes the one-line ``/etc/locale.gen`` the
RedHat and Alpine images lack; the Ubuntu ``locales`` deb already owns the
distro's full file, so that family is left alone. The example does not
provision it itself.

Every failure mode of the run -- an unreachable host, a rejected elevation,
a missing or ambiguous definition line, or a ``locale-gen`` that exits
non-zero -- reaches ``main`` as a typed error whose message already names
the host, so ``main`` catches them and prints one line each instead of a
traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads ``locale -a`` and
``/etc/locale.gen`` for real, and enables the locale with the family's own
escalator where needed.

No request carries a ``when`` guard: a locale is a locale on every Linux
distribution, so the deploy runs on the ``"Alpine"``, ``"Ubuntu"`` and
``"RedHat"`` hosts alike and no step renders as ``[skipped: when guard
...]`` in its lockstep slot. What the static ``host.family`` does decide is
the *spelling* -- ``locale_name`` returns musl's ``fr_FR`` for the Alpine
host and ``fr_FR.UTF-8`` for the glibc ones, because the ``Locales`` fact
normalizes only a ``utf8`` suffix to ``UTF-8`` and would never invent a
charset musl does not print -- and the escalator, since the Alpine demo host
ships no ``sudo`` binary and rides the driver's passwordless ``doas -n``.

The run is self-restoring: ``main`` snapshots the ``Locales`` fact before
applying, and a cleanup deploy in a ``finally`` disables the locale again on
every host that did not already have it enabled before the run. ``--check``
(``-c``) stops after the read-only dry plan and skips the cleanup because
nothing is applied.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_op_locale.py --inventory inventory.json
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


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated commands need the driver's passwordless ``doas -n``, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def locale_name(host: Host) -> str:
    """How this host's libc spells the French locale the request manages.

    Reads only the static ``host.family``: glibc lists ``fr_FR.UTF-8`` in
    ``locale -a`` (and its ``/etc/locale.gen`` line carries that charset),
    while musl prints the bare ``fr_FR``. Asking a musl host for
    ``fr_FR.UTF-8`` would miss both the fact listing and the seeded
    definition line, so the name is chosen per family -- an argument choice,
    not a filter: every host still gets the request.
    """
    return "fr_FR" if host.family == "Alpine" else "fr_FR.UTF-8"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the family's French locale is enabled, elevated.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases; whether the locale is already generated -- and whether
    its definition line exists at all -- is decided inside the operation
    against the freshly gathered facts, per phase.
    """
    doas = is_alpine(host)
    yield op(
        server.locale,
        name="Enable French locale",
        locale=locale_name(host),
        sudo=not doas,
        doas=doas,
    )


async def _read_locales(
    inventory: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """One unprivileged ``Locales`` snapshot over every inventory host.

    The mapping records which locales each host listed before the run, so the
    cleanup deploy can disable only the locale this example enabled. Every
    connection opened here is closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return await gather_fact(hosts, server.Locales)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, list[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: disable the locale only where it was absent before.

    *snapshot* maps each host name to the locales it listed before the run.
    The returned deploy disables the managed locale on a host whose snapshot
    did not include it, leaving a locale that was already enabled untouched.
    Both phases look the host up in the frozen mapping, so the sequence is
    deterministic, and a run that already restored the locale is a no-op.
    """

    def cleanup_locale(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        locale = locale_name(host)
        if locale not in snapshot.get(host.name, []):
            yield op(
                server.locale,
                name="Disable the example locale",
                locale=locale,
                present=False,
                sudo=not doas,
                doas=doas,
            )

    return cleanup_locale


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

        snapshot = await _read_locales(inventory)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. The Locales listing and the
        # /etc/locale.gen text are still gathered over SSH (read-only) so
        # the plan reflects each host's real pre-deployment state; nothing
        # is uploaded or installed.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Each host
            # gets its locale enabled where it differs; a second run plans no
            # change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Disable the example locale again whatever happened above -- the
            # shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Disabling the example locale ==")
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
        # A host whose ``/etc/locale.gen`` has no line matching the locale --
        # or more than one -- raises here, before anything is sent. The
        # ``provision_server.py --present True`` prerequisite is exactly what
        # keeps the demo hosts out of this branch; the message names the host
        # and the lookup failure.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # An install step or ``locale-gen`` exited non-zero (a broken
        # locale definition, for instance). The typed message already names
        # the host, the credential-free command and its stderr, so print
        # just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())