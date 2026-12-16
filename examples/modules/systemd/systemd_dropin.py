# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a systemd unit drop-in override with ``systemd.dropin``.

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

``systemd.dropin`` is a reemote original. A drop-in is a fragment under
``/etc/systemd/system/<unit>.d/<name>.conf`` that overrides selected settings of
a vendor unit without editing the packaged file. The operation writes the
fragment only when its content differs from what is already there (idempotent
through the in-namespace content fact), then chains ``systemctl daemon-reload``
so systemd re-reads the unit; ``restart=True`` would additionally restart the
unit so the running process picks up the override. ``present=False`` removes the
fragment (and reloads) instead.

The write follows the ``dnf.repo`` spool pattern: an **unprivileged** scp
transfer spools the text into a dest-derived ``/tmp`` directory, then an **elevated**
``sh -c`` install creates the ``.d`` directory, copies the file into place,
``chmod 0644`` it and removes the spool. Only the install is escalated -- the
transfer itself never is -- so the request is flagged ``sudo=True`` while the
file lands root-owned with predictable permissions.

The parameter is ``filename`` (not ``name``): ``name`` is a reserved ``op``
meta-parameter consumed by the driver and never forwarded to the operation, so
a file operation exposes its file name under a distinct keyword. ``.conf`` is
appended when missing. ``global_scope=True`` selects the all-users unit-file
tree under ``/etc/systemd/user`` instead and manages only the file itself (no
manager reload or restart can be chained in that scope, and it cannot be
combined with ``user_mode``/``machine``/``user_name``); a per-user
home-directory drop-in remains a ``files.edit`` recipe. ``daemon_reload``
defaults to True for system scope and False for global scope, and an explicit
True is rejected globally; ``restart=True`` chains a restart after the write.
``no_block`` and ``force`` are forwarded to the chained daemon-reload and
restart commands.

The script yields the *same* httpd request twice to show idempotence across the
two phases: the prepare phase plans both as changes when the override is absent
(nothing is sent in prepare), while the apply phase writes on the first and
reports the second as a no-op, because the fresh per-step fact cache now sees
the content the first step installed. The second request passes
``daemon_reload=True`` explicitly and both set ``no_block=True``/``force=True``.
It then installs two drop-ins on the static ``systemd-tmpfiles-clean`` unit:
one with ``daemon_reload=False`` and ``restart=True`` so the write is followed
only by the restart, and one with the default ``daemon_reload=None`` (which is
``True`` in system scope) and ``restart=True`` so the write chains both
daemon-reload and restart through a second, distinct fragment. It also installs
a drop-in under ``global_scope=True`` for the nonexistent ``reemote-example``
unit so the all-users file tree is exercised without any manager command.

**This operation writes root-owned configuration and reloads systemd, so the
shared demo hosts need the file-install capability the SELinux host policy
section of the docs describes.** Every request carries ``when=is_supported``,
reading only static ``host.family`` so hosts outside ``SUPPORTED_FAMILIES``
(``"Ubuntu"`` and ``"RedHat"``, imported from ``provision_systemd.py``) -- such
as the OpenRC ``alpine`` host -- are skipped rather than failing on a missing
``systemctl``.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
The example is self-restoring: a cleanup deploy in ``finally`` removes the
httpd, safe-unit, chain and global drop-ins again (``present=False``; the
system-scope removals also daemon-reload with ``no_block``/``force``), even
after a failed apply. Removal deletes the drop-in file only, so an empty
``.d`` directory created by the install may remain on the host; ``--check``
never runs the cleanup.

Run it with::

    uv run python examples/modules/systemd/systemd_dropin.py --inventory inventory.json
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

# The unit the drop-in extends. A bare name gets ``.service`` appended.
UNIT = "httpd"

# The drop-in name; the file becomes
# /etc/systemd/system/httpd.service.d/override.conf (``.conf`` appended).
FILENAME = "override"

# The override fragment. An immutable module-level constant, so the same bytes
# are compared and written in both phases (a mutable container would trip the
# determinism guard and the offline example harness).
DROPIN_CONTENT = "[Service]\nEnvironment=FOO=bar\n"

# The static, normally inactive unit used to exercise daemon_reload=False and
# restart=True without touching a running service.
SAFE_UNIT = "systemd-tmpfiles-clean"
SAFE_FILENAME = "reemote-example"
SAFE_CONTENT = "[Service]\nEnvironment=REEMOTE_EXAMPLE=1\n"

# A second fragment on the same unit so the default daemon_reload + restart
# chain writes a new file instead of taking the idempotent no-op path.
CHAIN_FILENAME = "reemote-example-chain"
CHAIN_CONTENT = "[Service]\nEnvironment=REEMOTE_EXAMPLE_CHAIN=1\n"

# The nonexistent unit used to exercise the all-users global scope.
GLOBAL_UNIT = "reemote-example"
GLOBAL_FILENAME = "reemote-example"
GLOBAL_CONTENT = "[Service]\nEnvironment=REEMOTE_EXAMPLE_GLOBAL=1\n"



def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the httpd drop-in -- twice -- plus safe-unit and global drop-ins.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=is_supported`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd.dropin,
        name="Install httpd drop-in",
        unit=UNIT,
        filename=FILENAME,
        content=DROPIN_CONTENT,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Re-install httpd drop-in (no-op)",
        unit=UNIT,
        filename=FILENAME,
        content=DROPIN_CONTENT,
        daemon_reload=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Install a safe-unit drop-in without daemon-reload, then restart",
        unit=SAFE_UNIT,
        filename=SAFE_FILENAME,
        content=SAFE_CONTENT,
        daemon_reload=False,
        restart=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Install a safe-unit drop-in with default daemon-reload, then restart",
        unit=SAFE_UNIT,
        filename=CHAIN_FILENAME,
        content=CHAIN_CONTENT,
        restart=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Install a drop-in in the all-users unit-file scope",
        unit=GLOBAL_UNIT,
        filename=GLOBAL_FILENAME,
        content=GLOBAL_CONTENT,
        global_scope=True,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example drop-ins again (system removals reload systemd)."""
    yield op(
        systemd.dropin,
        name="Remove the example httpd drop-in",
        unit=UNIT,
        filename=FILENAME,
        content=DROPIN_CONTENT,
        present=False,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Remove the example safe-unit drop-in",
        unit=SAFE_UNIT,
        filename=SAFE_FILENAME,
        content=SAFE_CONTENT,
        present=False,
        daemon_reload=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Remove the example chain safe-unit drop-in",
        unit=SAFE_UNIT,
        filename=CHAIN_FILENAME,
        content=CHAIN_CONTENT,
        present=False,
        daemon_reload=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.dropin,
        name="Remove the example all-users drop-in",
        unit=GLOBAL_UNIT,
        filename=GLOBAL_FILENAME,
        content=GLOBAL_CONTENT,
        present=False,
        global_scope=True,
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
            # Undo the example drop-in whatever happened above -- the shared host
            # must come back as the sweep found it. A cleanup failure must not
            # replace the apply error: print it and exit non-zero only when the
            # apply succeeded.
            print("\n== Cleaning up the example httpd drop-in ==")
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