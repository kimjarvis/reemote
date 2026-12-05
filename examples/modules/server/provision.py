# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the mount prerequisites on real hosts of every family before ``server_mount.py`` runs.

This is a *usage* example, not part of the library. It is the prerequisite
step for ``server_mount.py``: ``server.mount`` manages mounted filesystems,
not the storage behind them -- the mount target directory must already exist
and the device must be present -- and the demo hosts ship neither ``/data``
nor ``/scratch`` nor a spare data disk (only ``/dev/sda``). So the mount
example awaits ``provision_mounts`` from this module before it reads or
mutates any mount state, and runs even on a host with no spare disk.

Provisioning is the reemote equivalent of two shell steps::

    sudo mkdir -p /data /scratch
    sudo sh -c 'set -e; truncate -s 512M /var/lib/reemote-data.img && ...losetup/blkid/mkfs... && ln -sfn /dev/loopN /dev/reemote-data'

The first is a real operation: ``create_mount_points`` yields one
``files.directory`` request per mount point, driven by ``run`` over the
default ``Host.from_inventory`` factory, so the directories are created over
the real SSH transport and are idempotent on the ``Directory`` fact -- a host
that already carries them plans no change.

The second has no operation counterpart -- reemote's ``server`` module
manages mounts, not loop devices or filesystems -- so it rides a ``Shell``
*action* through ``gather_action``. Actions act immediately and cannot run
inside a deploy (prepare must never send, and the generator is re-invoked
per phase), so ``provision_mounts`` awaits the directory deploy to
completion first and only then fans the loop-device setup out. The compound
command is idempotent, and it runs under ``set -e`` because the trailing
``ln`` would otherwise report success over any failing step before it: the
image is truncated to ``IMAGE_SIZE`` (created when absent, grown when an
earlier run left a smaller one), the loop device already attached to it is
found through ``losetup -j`` so a second run reuses it instead of leaking
another, and the filesystem is written *only when the device does not already
carry the requested type* -- a brand-new image, an unformatted leftover and a
wrong-type leftover are each repaired, while a matching image is re-attached
without reformatting (loop attachments do not survive a reboot, the image
does). The symlink to the device name the mount example requests is created
last, so the name only ever appears once the image behind it is really
mountable. The whole command rides an explicit ``sh -c`` because
sudo execs its command directly rather than through a shell. The action's
exit status is data, so a non-zero result is raised as a ``CommandError``
naming the host, while an unreachable host or a rejected elevation
still raises ``HostConnectionError`` / ``PrivilegeError``.

Two of the choices above exist because a host's disks cannot be assumed.
``DEVICE_LINK`` is the example's own name in ``/dev`` and not a plausible
partition such as ``/dev/sdb1``: nothing tells the example that a real second
disk sits unused on the machine it runs on, and ``ln -sfn`` would replace that
device node with a symlink. And ``IMAGE_SIZE`` is 512 MiB rather than the
64 MiB that used to suffice, because Enterprise Linux 10 ships xfsprogs 6.16,
which refuses to format anything below 300 MiB (``Filesystem must be larger
than 300MB.``) -- on such a host the small image stayed raw, the masked
``mkfs`` failure went unseen, and ``server.mount`` ended in
``mount: /data: wrong fs type, bad option, bad superblock``. ext4 takes the
same 512 MiB without complaint, so every family provisions one way.

Both steps run on every family, and nothing carries a ``when`` guard: a
``[skipped: when guard ...]`` slot on one host would leave that host without
the device ``server_mount.py`` goes on to mount. What the family does decide
is *which* filesystem the backing image carries. The RedHat demo kernels ship
no ext4 support at all -- ``ext4`` is absent from ``/proc/filesystems`` and
``modprobe ext4`` is refused -- so ``MOUNT_FILESYSTEMS`` gives those hosts an
xfs image, while the Alpine and Ubuntu hosts, whose kernels do list ext4,
keep the ext4 one. ``filesystem_for`` reads only the static
``host.family``, so the example requests exactly the type that was formatted
here. The escalator is chosen the same static way: the Alpine demo host has
no ``sudo`` binary, so its ``mkdir`` and loop setup ride the driver's
passwordless ``doas -n`` while the other hosts elevate through ``sudo``.

The module is importable (``from provision import provision_mounts``) and
also runnable on its own to provision the hosts without running the example::

    uv run python examples/modules/server/provision.py
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    files,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The mount points server_mount.py manages: /data is mounted, /scratch is
# ensured unmounted. A module-level tuple, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
MOUNT_POINTS = ("/data", "/scratch")

# The loop-backed stand-in for the spare disk the demo hosts lack: a 512M
# image attached to a free loop device, formatted with the family's own
# filesystem, and exposed under the device name the mount example requests.
# The name belongs to the example (``/dev/reemote-data``) instead of
# imitating a real partition, so running the example can never hide a host's
# own second disk; the size clears EL 10's xfsprogs floor of 300 MiB below
# which ``mkfs.xfs`` refuses to write a filesystem at all.
BACKING_IMAGE = "/var/lib/reemote-data.img"
DEVICE_LINK = "/dev/reemote-data"
IMAGE_SIZE = "512M"

# The filesystem per inventory family, chosen from what the running demo
# kernel actually supports: the RedHat kernels carry no ext4 module (it is
# absent from /proc/filesystems and modprobe ext4 is refused), so those hosts
# get xfs, while the Alpine and Ubuntu kernels list ext4. A family missing
# from the table falls back to DEFAULT_FILESYSTEM.
MOUNT_FILESYSTEMS = {"Alpine": "ext4", "Ubuntu": "ext4", "RedHat": "xfs"}
DEFAULT_FILESYSTEM = "ext4"

# The formatting command for each filesystem type. Both forms are quiet and
# force overwriting the (fresh) image, which is what mkfs needs on a loop
# device that already carries an old signature.
MKFS_COMMANDS = {"ext4": "mkfs.ext4 -q -F", "xfs": "mkfs.xfs -q -f"}

# The idempotent loop-device setup, under ``set -e`` so no step can fail
# behind the trailing ``ln`` and still report a provisioned host. The image is
# truncated to the requested size (sparse, so this creates it when absent and
# grows an older smaller one). ``losetup -j`` lists the attachments of the
# backing file, so the second run finds the first run's device instead of
# leaking another one, and ``losetup -c`` re-reads a reused device's capacity
# after the image grows. The format runs only when ``blkid`` reports a type
# other than the requested one -- ``blkid`` ships in the same util-linux
# package as ``losetup``, so wherever the loop step works this probe does too
# -- which repairs an unformatted or wrong-type leftover while leaving a
# healthy image (and its data) alone across a reboot.
def _loop_setup(fs_type: str) -> str:
    mkfs = MKFS_COMMANDS[fs_type]
    return (
        "set -e; "
        f"truncate -s {IMAGE_SIZE} {BACKING_IMAGE}; "
        f"L=$(losetup -j {BACKING_IMAGE} | cut -d: -f1); "
        f'if [ -z "$L" ]; then L=$(losetup -f --show {BACKING_IMAGE}); fi; '
        f'if [ "$(blkid -o value -s TYPE "$L")" != {fs_type} ]; then '
        f'losetup -c "$L"; {mkfs} "$L"; fi; '
        f'ln -sfn "$L" {DEVICE_LINK}'
    )


def loop_command(family: str) -> str:
    """The elevated setup command for one family's backing image.

    Reads only the static family string, so the same inventory entry always
    produces the same command; the whole compound rides an explicit
    ``sh -c`` carrier (the Script action's precedent), because the escalation
    execs its command directly rather than through a shell.
    """
    return f"sh -c {shlex.quote(_loop_setup(filesystem_of(family)))}"


def filesystem_of(family: str) -> str:
    """The backing filesystem of one inventory family."""
    return MOUNT_FILESYSTEMS.get(family, DEFAULT_FILESYSTEM)


def filesystem_for(host: Host) -> str:
    """The filesystem this host's backing image carries.

    Reads only the static ``host.family``, so ``server_mount.py`` and this
    module always agree on the type -- and no request has to be skipped on
    the host that cannot do ext4.
    """
    return filesystem_of(host.family)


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


def create_mount_points(host: Host) -> Generator[OperationRequest]:
    """Create the mount target directories -- the first prerequisite.

    A branch-free deploy yielding one ``files.directory`` request per mount
    point, so the sequence is identical in the prepare and apply phases.
    ``files.directory`` is idempotent on the ``Directory`` fact: a host that
    already carries the directory plans no change. Creating root-owned
    directories writes system state, so each request is elevated -- through
    ``sudo`` on the Ubuntu and RedHat hosts, through ``doas`` on the Alpine
    one, which has no ``sudo``.
    """
    doas = is_alpine(host)
    for path in MOUNT_POINTS:
        yield op(
            files.directory,
            name=f"Ensure mount point {path}",
            path=path,
            sudo=not doas,
            doas=doas,
        )


async def provision_mounts(inventory: list[dict[str, Any]]) -> None:
    """Provision the mount points and the loop-backed device on every host.

    The prerequisite ``server_mount.py`` awaits before its own logic. Every
    inventory family is provisioned -- an unprovisioned host would be left
    without the device the mount example goes on to request -- and each host
    is set up with the filesystem its own kernel supports. Returns nothing
    and prints nothing: it is a pure helper, and the caller (the example's
    ``main`` or this module's) owns the output.

    Two barriers, in order:

    1. ``run`` drives ``create_mount_points`` (a ``files.directory`` deploy)
       to completion over the real SSH transport, closing its own hosts.
    2. ``gather_action`` fans the ``Shell`` loop-device setup out across
       freshly built hosts and closes them when it finishes. It runs only
       after the deploy barrier, because an action cannot run inside a
       deploy. The hosts are fanned out per family, since each family needs
       its own ``mkfs`` and its own escalator.

    A non-zero setup exit is raised as a ``CommandError`` naming the host
    (the action's exit status is otherwise data); an unreachable host or a
    rejected elevation raises ``HostConnectionError`` / ``PrivilegeError``
    from either step.
    """
    # 1. Create the mount points. ``run`` owns and closes the hosts it
    #    materializes.
    await run(inventory, create_mount_points)

    # 2. Provision the loop-backed device, family by family: the filesystem
    #    to format and the escalator to use both come from the static family.
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in inventory:
        by_family.setdefault(str(entry.get("family", "")), []).append(entry)

    for family, entries in by_family.items():
        # ``gather_action`` re-connects (the deploy closed its hosts) and
        # closes them again when it finishes, so build fresh ones.
        hosts = [Host.from_inventory(entry) for entry in entries]
        doas = family == "Alpine"
        command = loop_command(family)
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
        for name, result in results.items():
            if result["exit_status"] != 0:
                carrier = "doas" if doas else "sudo"
                raise CommandError(
                    name,
                    f"{carrier} {command}",
                    result["exit_status"],
                    result["stderr"],
                )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    planned = ", ".join(
        f"{entry['host']} ({filesystem_of(str(entry.get('family', '')))})"
        for entry in inventory
    )
    print(f"\n== Provisioning mount prerequisites on: {planned} ==")
    try:
        await provision_mounts(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Mount points created and /dev/reemote-data provisioned ==")


if __name__ == "__main__":
    asyncio.run(main())
