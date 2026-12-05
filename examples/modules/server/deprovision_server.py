# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the server examples' prerequisites after the directory sweep.

This is a *usage* example, not part of the library. It is the teardown twin of
both provisioners in this directory, ``provision.py`` (the mount prerequisites
``server_mount.py`` awaits) and ``provision_server.py`` (the tools, locale.gen
seed and web servers), walking every action back::

    sudo systemctl stop nginx && sudo systemctl disable nginx    # Ubuntu
    sudo systemctl stop httpd && sudo systemctl disable httpd    # RedHat
    doas rc-service nginx stop && rc-update del nginx            # Alpine
    sudo umount /data; losetup -d <loop>; rm link image          # mounts
    sudo rm -d /data /scratch                                    # mount points
    sudo rm -f /etc/locale.gen                                   # EL/Alpine seed
    sudo apt-get purge -y lsb-release locales nginx              # Ubuntu
    sudo dnf -y remove lsb_release redhat-lsb-core \\
        glibc-langpack-fr httpd epel-release                     # RedHat
    doas apk delete lsb-release-minimal musl-locales \\
        nginx nginx-openrc                                       # Alpine

The barriers run in reverse dependency order. First the web units the examples
started are stopped and disabled -- while their init scripts still exist --
through ``systemd.service`` (``running=False``, ``enabled=False``) on the two
sudo families and ``openrc.service`` on Alpine; every request is fact-gated, so
a host where an example never brought the unit up sends nothing. Then the mount
storage: one elevated ``Shell`` action per family (``doas`` on Alpine) unmounts
``/data``/``/scratch`` only if ``/proc/mounts`` still lists them, detaches every
loop attachment of the backing image found through ``losetup -j``, and deletes
the ``/dev/reemote-data`` symlink and ``/var/lib/reemote-data.img`` -- guarded
so a never-provisioned host exits 0 having changed nothing. With nothing
mounted, a ``files.directory`` deploy with ``present=False`` takes back the two
mount points (neither exists in the base images), and a ``files.file`` request
with ``present=False`` removes the one-line ``/etc/locale.gen`` seed -- only on
the two families that had no file before; Ubuntu's belongs to the ``locales``
package the purge below removes.

Last the package removals, over the union of every name either provisioner
branch could install (both lsb spellings, both web steps): names the host never
had are fact-gated no-ops. ``curl`` is deliberately absent from every removal
tuple -- it ships in all three base images and the other directories' examples
rely on it, so purging it would not return the host to its pre-provision state
but below it. EPEL goes last inside the RedHat transaction, which is what the
lsb RPM came from; dnf removes dependents before their repository file either
way, and a host that carried EPEL before the sweep keeps it because
``dnf.packages`` only removes what it is named and the provisioner installed it
here -- the same convention as every sibling teardown.

The module is runnable on its own::

    uv run python examples/modules/server/deprovision_server.py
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
    OperationRequest,
    PrivilegeError,
    Shell,
    apk,
    apt,
    dnf,
    files,
    gather_action,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision import BACKING_IMAGE, DEVICE_LINK, MOUNT_POINTS
from provision_server import (
    ALPINE_SERVER_PACKAGES,
    ALPINE_WEB_PACKAGES,
    EPEL_PACKAGES,
    LOCALE_GEN_PATH,
    LSB_PACKAGE_CANDIDATES,
    REDHAT_TOOL_TAIL,
    REDHAT_WEB_PACKAGES,
    UBUNTU_SERVER_PACKAGES,
    UBUNTU_WEB_PACKAGES,
)

# ``curl`` ships in every base image and other directories' examples poll with
# it, so it is kept on every family even though both provisioners name it.
CURL_PACKAGE = "curl"

# The web unit each family's wait examples start and enable. The provisioner
# only installs the daemon; the examples bring the unit up, and this is the
# reverse of that step while the init scripts still exist.
WEB_UNITS = {"Ubuntu": "nginx", "RedHat": "httpd", "Alpine": "nginx"}

# Every package either provisioner could install on each family, minus the kept
# ``curl``: both lsb spellings for RedHat (the branch is host-decided), EPEL and
# the web apk(s). Absent names are fact-gated no-ops on removal.
def _removed_packages(*groups: tuple[str, ...]) -> tuple[str, ...]:
    """Union of ``groups`` without :data:`CURL_PACKAGE`, order preserved."""
    seen = dict.fromkeys(name for group in groups for name in group)
    return tuple(name for name in seen if name != CURL_PACKAGE)


UBUNTU_REMOVED_PACKAGES = _removed_packages(UBUNTU_SERVER_PACKAGES, UBUNTU_WEB_PACKAGES)
REDHAT_REMOVED_PACKAGES = _removed_packages(
    LSB_PACKAGE_CANDIDATES, REDHAT_TOOL_TAIL, REDHAT_WEB_PACKAGES, EPEL_PACKAGES
)
ALPINE_REMOVED_PACKAGES = _removed_packages(ALPINE_SERVER_PACKAGES, ALPINE_WEB_PACKAGES)

# The mount storage teardown, guarded at every step so a host that never ran
# ``provision.py`` answers exit 0 having changed nothing: unmount what is
# mounted, detach exactly the loop devices attached to the backing image
# (``losetup -j`` prints ``<dev>: ...`` rows), then drop the symlink and the
# image. ``set -e`` so a failing umount is reported instead of hidden behind a
# trailing guard that always succeeds.
def _mount_teardown() -> str:
    return (
        "set -e; "
        "for p in " + " ".join(MOUNT_POINTS) + "; do "
        'if grep -q " $p " /proc/mounts; then umount "$p"; fi; done; '
        f'for L in $(losetup -j {BACKING_IMAGE} | cut -d: -f1); do losetup -d "$L"; done; '
        f"if [ -L {DEVICE_LINK} ]; then rm {DEVICE_LINK}; fi; "
        f"if [ -f {BACKING_IMAGE} ]; then rm -f {BACKING_IMAGE}; fi"
    )


MOUNT_TEARDOWN_COMMAND = f"sh -c {_mount_teardown()!r}"


def unstart_web(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the family's web unit the examples started.

    One ``systemd.service`` request on the sudo families, ``openrc.service`` on
    the OpenRC one -- the same pairing the incus teardown uses. Fact-gated on
    the service state, so an example that never started the unit leaves a host
    that already had it stopped with no request to send.
    """
    unit = WEB_UNITS[host.family]
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name=f"Stop and disable {unit}",
            service=unit,
            running=False,
            enabled=False,
            doas=True,
        )
    else:
        yield op(
            systemd.service,
            name=f"Stop and disable {unit}",
            service=unit,
            running=False,
            enabled=False,
            sudo=True,
        )


def remove_mount_points(host: Host) -> Generator[OperationRequest]:
    """Delete the two mount points ``create_mount_points`` made (fact-gated)."""
    doas = host.family == "Alpine"
    for path in MOUNT_POINTS:
        yield op(
            files.directory,
            name=f"Remove mount point {path}",
            path=path,
            present=False,
            sudo=not doas,
            doas=doas,
        )


def unseed_locale_gen_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: delete the seeded ``/etc/locale.gen`` (the image had none)."""
    yield op(
        files.file,
        name="Remove the /etc/locale.gen seed",
        path=LOCALE_GEN_PATH,
        present=False,
        sudo=True,
    )


def unseed_locale_gen_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: the same seed removal, elevated through ``doas``."""
    yield op(
        files.file,
        name="Remove the /etc/locale.gen seed",
        path=LOCALE_GEN_PATH,
        present=False,
        doas=True,
    )


def remove_packages_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the tool debs and the nginx package."""
    yield op(
        apt.packages,
        name="Remove lsb-release, locales and nginx",
        packages=UBUNTU_REMOVED_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_packages_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove both candidate lsb spellings, the langpack, httpd, EPEL."""
    yield op(
        dnf.packages,
        name="Remove lsb, glibc-langpack-fr, httpd and epel-release",
        packages=REDHAT_REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_packages_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: delete the tool apks and both nginx apks."""
    yield op(
        apk.packages,
        name="Remove lsb-release-minimal, musl-locales, nginx and nginx-openrc",
        packages=ALPINE_REMOVED_PACKAGES,
        present=False,
        doas=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str, *, doas: bool) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check exits."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            prefix = "doas " if doas else "sudo "
            raise CommandError(name, f"{prefix}{command}", result["exit_status"], result["stderr"])


async def deprovision_server(inventory: list[dict[str, Any]]) -> None:
    """Tear the server prerequisites back down on every family.

    The mirror of ``provision_mounts`` and the three ``provision_server``
    steps in reverse: web units down, mount storage gone (one per-family
    ``Shell`` barrier first, then the directory deploy), the locale.gen seeds
    removed, and finally each family's package purge. Same error contract as
    the provisioners: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing command.
    """
    if not inventory:
        return

    # Barrier: unit stop/disable deploys (fact-gated per host).
    await run(inventory, unstart_web)

    # Barrier: the guarded mount storage teardown, family by family -- the
    # Alpine host has no sudo, so its action rides doas.
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in inventory:
        by_family.setdefault(str(entry.get("family", "")), []).append(entry)
    for family, entries in by_family.items():
        await _run_shell(entries, MOUNT_TEARDOWN_COMMAND, doas=family == "Alpine")

    # Barriers: mount point directories, locale seeds (two families), packages.
    await run(inventory, remove_mount_points)
    await run(
        [e for e in inventory if e.get("family") == "RedHat"], unseed_locale_gen_dnf
    )
    await run([e for e in inventory if e.get("family") == "Alpine"], unseed_locale_gen_apk)
    await run(
        [e for e in inventory if e.get("family") == "Ubuntu"], remove_packages_apt
    )
    await run(
        [e for e in inventory if e.get("family") == "RedHat"], remove_packages_dnf
    )
    await run(
        [e for e in inventory if e.get("family") == "Alpine"], remove_packages_apk
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    if not inventory:
        print("\n== No host in the inventory; nothing to deprovision ==")
        return

    print("== Deprovisioning the server prerequisites (deprovision_server.py) ==")
    try:
        await deprovision_server(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== server tools, locale.gen, web servers and mounts removed ==")


if __name__ == "__main__":
    asyncio.run(main())
