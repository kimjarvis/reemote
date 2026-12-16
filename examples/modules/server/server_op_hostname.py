# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set the system hostname on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.hostname`` operation, baseline ``server.hostname`` parity for
naming a machine: the deploy gives each host a fully-qualified name derived
from its inventory label (``app1`` becomes ``app1.example.com``), under
``sudo`` because setting the hostname needs root.

The operation is idempotent: it reads the ``Hostname`` fact (``uname -n``)
and yields a command only where the current name differs from the request,
so a host already named correctly plans no change and a second run is a
no-op everywhere. The ``Which`` fact picks the command form: a host with
``hostnamectl`` (systemd) gets ``hostnamectl set-hostname``, which also
persists the name across reboots; an older system without it gets the bare
``hostname`` command. The baseline's ``hostname_file`` upload branch is
deliberately dropped -- reemote's transfers cannot be elevated, so the
root-owned ``/etc/hostname`` write the baseline does through ``files.put`` has
no faithful equivalent; on a systemd host ``hostnamectl`` already persists
the name, so nothing is lost there.

Every failure mode of the run -- an unreachable host, a rejected elevation,
or a ``hostnamectl`` that exits non-zero (an invalid name, for instance) --
reaches ``main`` as a typed error whose message already names the host, so
``main`` catches them and prints one line each instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads ``uname -n`` and probes
``command -v hostnamectl`` for real, and sets the name under sudo where
needed.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``.

The run is self-restoring: ``main`` snapshots the ``Hostname`` fact before
applying, and a cleanup deploy in a ``finally`` sets each host's original name
back, so even a failed run leaves the machines named as it found them.
``--check`` (``-c``) stops after the read-only dry plan and skips the cleanup
because nothing is applied.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_op_hostname.py --inventory inventory.json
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
    Hostname,
    InventoryError,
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Name each host after its inventory label, under the example domain.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases; whether the name is already set is decided inside the
    operation against the freshly gathered ``Hostname`` fact, per phase.
    """
    doas = is_alpine(host)
    yield op(
        server.hostname,
        name="Set hostname",
        hostname=f"{host.name}.example.com",
        sudo=not doas,
        doas=doas,
    )


async def _read_hostnames(
    inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """One unprivileged ``Hostname`` snapshot over every inventory host.

    The mapping records each host's pre-run kernel name, so the cleanup deploy
    can set the original hostname back. Every connection opened here is closed
    again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        return await gather_fact(hosts, Hostname)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: set each host's pre-run hostname back.

    *snapshot* maps each host name to the name it answered before the run. The
    returned deploy restores it only when the snapshot recorded a non-empty
    name, and both phases look the host up in the frozen mapping, so the
    sequence is deterministic and a host already named as before is a no-op.
    """

    def cleanup_hostname(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        original = snapshot.get(host.name)
        if original:
            yield op(
                server.hostname,
                name="Restore the original hostname",
                hostname=original,
                sudo=not doas,
                doas=doas,
            )

    return cleanup_hostname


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

        snapshot = await _read_hostnames(inventory)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. The hostname and the hostnamectl probe
        # are still gathered over SSH (read-only) so the plan reflects each
        # host's real pre-deployment state; nothing is set.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Each host
            # gets its name set where it differs; a second run plans no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore each host's original name whatever happened above -- the
            # shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Restoring the original hostnames ==")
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
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``hostnamectl set-hostname`` (or bare ``hostname``) invocation
        # exited non-zero (an invalid name, for instance). The typed message
        # already names the host, the credential-free command and its stderr,
        # so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())