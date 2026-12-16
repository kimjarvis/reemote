# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: upload an in-memory stream to real hosts with files.put.

This is a *usage* example, not part of the library. It shows reemote's
first **non-shell** operation: ``files.put`` does not run a command string,
it copies content from the control machine over each host's asyncssh
connection using the scp protocol.

The source is an **IO-like object only** -- the baseline's ``files.put`` accepts
``str | IO[Any]``, but reemote deliberately supports just the stream form:
here a module-level ``io.BytesIO``. Two rules follow from that. The stream
must be *seekable*: it is rewound to position 0 before every read, so the
prepare-phase hash, the apply-phase hash and the copy itself all see the
same content. And because ``OperationRequest`` equality compares a stream
*by identity* -- an ``IO`` object hashes by identity too, so it satisfies the
request hashability rule -- the deploy must pass the same object in
both phases -- hence the module-level constant rather than a fresh
``BytesIO`` inside the generator (a new object per phase would trip the
determinism guard).

The idempotence check is content-based, mirroring the baseline's ``files.put``:
the source's sha1 (computed here on the control machine) is compared against
the remote file's (``RemoteFileSha1``, gathered with ``sha1sum`` over SSH), and
the transfer only happens when the two differ. The deploy puts the same stream
twice to prove it: the second put is a guaranteed no-op because the *first*
put's upload is visible to it through the fresh per-step fact cache -- exactly
the "act, then read" property the lockstep apply phase provides.

The transfer rides the connection as the login user, so the destination
must be writable by that user (``sudo``/``su`` do not apply to transfers);
here it is a path in ``/tmp``, which any login user can write, so the example
depends on no account's home directory existing.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, gathers the remote hash for real, and
receives the stream's content over scp when it differs.

No ``when`` guard is carried here: the deploy needs no OS-family eligibility
check, because every step is family-neutral -- a ``stat``/``sha1sum`` read plus
the unprivileged scp transfer of a module-level stream into world-writable
``/tmp``. The same deploy therefore runs on hosts in every family in the
inventory (``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"``), and plan and log show
a real command (or "no change") in each host's lockstep slot instead of a
``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.put`` and ``files.file`` and does not provision
anything itself. The inventory path is given by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines. ``--check`` stops
after the dry plan; a real run applies the puts and then removes the uploaded
file in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_put.py --inventory inventory.json
"""

import asyncio
import io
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

# The IO-like source, created once on the control machine: the same object
# is passed to every put in every phase, so the prepare and apply request
# sequences compare equal (OperationRequest compares it by identity).
LOCAL_SRC = io.BytesIO(b"hello from the reemote files.put example\n")

# The remote destination: a /tmp path, writable by whatever account the
# inventory logs in as, so the unprivileged scp transfer can create it.
REMOTE_DEST = "/tmp/reemote-put.txt"

def deploy(host: Host) -> Generator[OperationRequest]:
    """Put the same stream twice: the second put proves sha1 idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    Neither request is elevated: the copy goes over the connection's scp
    channel as the login user.
    """
    yield op(
        files.put,
        name="Upload message",
        src=LOCAL_SRC,
        dest=REMOTE_DEST,
    )
    yield op(
        files.put,
        name="Re-upload message",
        src=LOCAL_SRC,
        dest=REMOTE_DEST,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the uploaded file so the shared host is left as found."""
    yield op(
        files.file,
        name="Remove uploaded file (cleanup)",
        path=REMOTE_DEST,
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

        # --dry: prepare phase only. The remote sha1 is still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment state;
        # no content is transferred.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. The first put
            # transfers over scp; the second sees the uploaded hash and reports no
            # change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the uploaded file ==")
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
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
