# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Declare runtime files and directories with ``systemd.tmpfiles``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``), opening real asyncssh connections that
``run`` closes when it finishes.

``systemd.tmpfiles`` is a reemote original. A ``tmpfiles.d`` fragment under
``/etc/tmpfiles.d/<name>.conf`` declares files, directories and their
ownership/permissions that systemd-tmpfiles creates at boot (and on demand).
The operation writes the fragment only when its content differs from what is
already there (idempotent through the in-namespace content fact), then applies
it with ``systemd-tmpfiles --create <path>`` so the declared runtime paths exist
immediately rather than at the next boot. ``present=False`` removes the config
file only -- already-created runtime files are not cleaned up, which is a
separate ``systemd-tmpfiles --remove`` concern.

The write follows the ``dnf.repo`` spool pattern: an **unprivileged** scp
transfer spools the text into a dest-derived ``/tmp`` directory, then an **elevated**
``sh -c`` install copies it into ``/etc/tmpfiles.d``, ``chmod 0644`` it and
removes the spool. Only the install and the apply are escalated -- the transfer
never is -- so the request is flagged ``sudo=True``.

The parameter is ``filename`` (not ``name``): ``name`` is a reserved ``op``
meta-parameter consumed by the driver and never forwarded to the operation.
``.conf`` is appended when missing. This operation is **system-scope only**
(``/etc/tmpfiles.d`` is the system manager's path).

The script yields the *same* request twice to show idempotence across the two
phases: the prepare phase plans both as changes when the config is absent
(nothing is sent in prepare), while the apply phase writes and applies on the
first and reports the second as a no-op, because the fresh per-step fact cache
now sees the content the first step installed.

**This operation writes root-owned configuration and creates runtime paths, so
the shared demo hosts need the file-install capability the SELinux host policy
section of the docs describes.** Every request carries ``when=is_supported``,
reading only static ``host.family`` so hosts outside ``SUPPORTED_FAMILIES``
(``"Ubuntu"`` and ``"RedHat"``, imported from ``provision_systemd.py``) -- such
as the OpenRC ``alpine`` host -- are skipped rather than failing on a missing
``systemd-tmpfiles``.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
The example is self-restoring: a cleanup deploy in ``finally`` removes the
config again (``present=False``) and deletes the runtime directory it created
with ``files.directory(path="/run/myapp", present=False)``, even after a failed
apply, so the shared host is left as found; ``--check`` never runs the cleanup.

Run it with::

    uv run python examples/modules/systemd/systemd_tmpfiles.py --inventory inventory.json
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
    systemd,
    validate_inventory,
)

# The systemd provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd import SUPPORTED_FAMILIES, inventory_parser

# The config name; the file becomes /etc/tmpfiles.d/myapp.conf.
FILENAME = "myapp"

# A tmpfiles.d row declaring a runtime directory. An immutable module-level
# constant, so the same bytes are compared and written in both phases (a
# mutable container would trip the determinism guard and the example harness).
TMPFILES_CONTENT = "d /run/myapp 0755 root root -\n"



def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Declare the myapp runtime directory -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=is_supported`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd.tmpfiles,
        name="Declare myapp runtime directory",
        filename=FILENAME,
        content=TMPFILES_CONTENT,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.tmpfiles,
        name="Re-declare myapp runtime directory (no-op)",
        filename=FILENAME,
        content=TMPFILES_CONTENT,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example config and the runtime directory it created.

    ``systemd.tmpfiles`` with ``present=False`` removes the config file only,
    so the runtime directory the apply pass created is removed explicitly.
    """
    yield op(
        systemd.tmpfiles,
        name="Remove the example tmpfiles.d config",
        filename=FILENAME,
        content=TMPFILES_CONTENT,
        present=False,
        sudo=True,
        when=is_supported,
    )
    yield op(
        files.directory,
        name="Remove the myapp runtime directory",
        path="/run/myapp",
        present=False,
        sudo=True,
        when=is_supported,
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

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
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
            # Undo the example config and runtime directory whatever happened
            # above -- the shared host must come back as the sweep found it. A
            # cleanup failure must not replace the apply error: print it and
            # exit non-zero only when the apply succeeded.
            print("\n== Cleaning up the example tmpfiles entry ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())