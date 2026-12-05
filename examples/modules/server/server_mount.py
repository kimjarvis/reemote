# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: mount a data filesystem and unmount a scratch one on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.mount`` operation, baseline ``server.mount`` parity for managing
mounted filesystems: the deploy mounts ``/data`` from the example's own
stand-in device ``/dev/reemote-data`` with the
family's own filesystem type and the ``rw`` and ``noatime`` options, then
ensures the ``/scratch`` filesystem is unmounted, both elevated because
``mount``/``umount`` need root.

The operation is idempotent: it reads the ``Mounts`` fact (the mounted
filesystems from ``/proc/self/mountinfo``) and yields a ``mount`` only when
the mount point is absent, an ``umount`` only when it is present, and a
``mount -o remount,...`` only when an already-mounted filesystem is missing
some of the requested options -- so a second run is a no-op everywhere.
When ``path`` is not found directly but ``device`` is given, the mount is
located by device instead (the baseline's fallback for paths whose spelling
differs from the kernel's listing), and that found mount point is what an
unmount or remount acts on. Like the baseline, ``/etc/fstab`` is never
touched: a mount made this way does not survive a reboot unless an fstab
entry is managed separately (a ``files.edit`` recipe).

The operation itself still requires an existing mount target directory and
a present device -- it does not create ``/data`` or partition disks -- so
this example provisions its own prerequisites before deploying: ``main``
first awaits ``provision_mounts`` from the sibling ``provision.py``, which
creates ``/data`` and ``/scratch`` with ``files.directory`` and attaches a
512M loop-backed image under the name the deploy then requests (the demo
hosts have no spare disk, only ``/dev/sda``, and a host's own second disk
cannot be assumed free, so the name is the example's own ``/dev/reemote-data``
instead of a partition spelling like ``/dev/sdb1``). Both steps run on every
family, and so does this deploy: the loop
attachment does not survive a reboot, but provisioning re-attaches the
existing image and reformats only a device that does not already carry the
family's filesystem type. A
``mount``/``umount`` that still exits non-zero (a busy filesystem on
unmount, for instance) fails the run with a typed ``CommandError``, which
``main`` reports as one line; an already-unmounted ``/scratch`` simply plans
no change.

Every failure mode of the run -- an unreachable host, a rejected elevation,
or a ``mount``/``umount`` that exits non-zero (a missing device, a busy
filesystem on unmount) -- reaches ``main`` as a typed error whose message
already names the host, so ``main`` catches them and prints one line each
instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads ``/proc/self/mountinfo`` for real,
and runs ``mount``/``umount`` under sudo where needed.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``. The filesystem type is picked the same
static way (``filesystem_for``): the RedHat demo kernels ship no ext4
module, so those hosts mount the xfs image ``provision.py`` formatted for
them while the Alpine and Ubuntu hosts mount ext4. Both the request here and
the provisioning there read the same table, so no host is ever asked to
mount a type its kernel cannot read.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_mount.py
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
    server,
    validate_inventory,
)

# The mount provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision import DEVICE_LINK, filesystem_for, provision_mounts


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
    """Mount /data with the requested options, then unmount /scratch.

    The request sequence is identical in the prepare and apply phases -- the
    only per-host choice is ``fs_type``, read from the static
    ``host.family``; whether a mount is missing (or needs an options
    remount) is decided inside the operation against the freshly gathered
    ``Mounts`` fact, per phase.
    """
    doas = is_alpine(host)
    yield op(
        server.mount,
        name="Mount data filesystem",
        path="/data",
        device=DEVICE_LINK,
        fs_type=filesystem_for(host),
        options=("rw", "noatime"),
        sudo=not doas,
        doas=doas,
    )
    yield op(
        server.mount,
        name="Unmount scratch filesystem",
        path="/scratch",
        mounted=False,
        sudo=not doas,
        doas=doas,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Provision the mount points and the loop-backed stand-in device on
        # every host before anything below reads or mutates mount state, so
        # the example runs even on a host with no spare disk (see
        # provision.py).
        print("\n== Provisioning mount prerequisites (provision.py) ==")
        await provision_mounts(inventory)

        # --dry: prepare phase only. The mount list is still gathered over
        # SSH (read-only) so the plan reflects each host's real pre-deployment
        # state; nothing is mounted or unmounted.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts. Step 1
        # mounts /data where missing (or remounts it with the missing
        # options); step 2 unmounts /scratch where present.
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
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``mount``/``umount`` invocation exited non-zero (the device does
        # not exist on this host, or the filesystem is busy on unmount, for
        # instance). The typed message already names the host, the
        # credential-free command and its stderr, so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())