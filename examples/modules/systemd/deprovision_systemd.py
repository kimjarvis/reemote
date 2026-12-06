# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the systemd directory's unit state after the directory sweep.

This is a *usage* example, not part of the library. ``systemd_service.py``
starts and enables the Apache unit -- ``apache2`` on the Debian host, ``httpd``
on the Enterprise Linux one -- and leaves it there, which is issue #107's class
A residue seen from this side: an Apache parked on port ``80`` makes the next
directory that starts a web server die on
``could not bind to address [::]:80``. ``systemd_dropin.py`` additionally
installs an override beside that unit::

    sudo systemctl stop apache2 && sudo systemctl disable apache2   # Ubuntu
    sudo systemctl stop httpd && sudo systemctl disable httpd       # RedHat
    sudo rm /etc/systemd/system/httpd.service.d/override.conf

Two barriers, in reverse dependency order and each fact-gated, so a host the
examples never landed on (an OpenRC entry, or one already torn down) sends
nothing and a re-run converges clean. First the unit goes down and off boot
*while its unit file still exists* -- and this time the unit file is all there is
to it: the directory installed no package, so this is a stop-and-disable rather
than the purge the sibling teardowns end with. Then ``systemd.dropin`` with
``present=False`` and the example's own ``unit``/``filename``/``content``
deletes ``/etc/systemd/system/httpd.service.d/override.conf``. The removal needs
no separate ``systemd.daemon_reload`` request: the operation's ``daemon_reload``
default is True for system scope, so it reloads the manager itself.

Three things are deliberately *not* reversed. There is no package transaction to
undo: no script in this directory installs Apache, so the teardown stops and
disables the unit but leaves the ``httpd``/``apache2`` RPM or deb exactly where it
found it -- purging a daemon another directory may still need would take the host
below its pre-sweep state rather than back to it. ``systemd_mask.py`` closes with
its own ``masked=False`` request, restoring the unit to the state it found, and
``systemd_preset.py`` only re-applies the distribution's preset policy (it writes
no file), so both leave nothing for a boundary teardown to collect. The
fact examples (``systemd_systemd_*``, ``systemd_reset_failed``) are read-only.
``systemd_sysusers`` and ``systemd_tmpfiles`` do write
``/etc/sysusers.d/myapp.conf`` and ``/etc/tmpfiles.d/myapp.conf`` and declare a
``myapp`` account with a runtime directory; those declarations are out of scope
here -- they hold no port, and deleting a declaration file while its account
stays would be a half-undo of the wrong kind.

The module is runnable on its own::

    uv run python examples/modules/systemd/deprovision_systemd.py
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
    OperationRequest,
    PrivilegeError,
    op,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from systemd_dropin import DROPIN_CONTENT, FILENAME, UNIT
from systemd_service import is_systemd, web_server_unit

# The repository inventory, resolved from this file so the script runs from any
# working directory. Read inside :func:`main` rather than at import, so that
# importing the module touches no host state at all.
INVENTORY_PATH = _HERE.parents[2] / "inventory.json"

# A teardown barrier: the same shape the directory's deploys have.
Deploy = Callable[[Host], Generator[OperationRequest]]


def stop_units(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the Apache unit ``systemd_service.py`` brought up.

    The unit name comes from the example's own ``web_server_unit`` branch on
    static ``host.family``, so the teardown names ``apache2`` where the deploy
    named ``apache2`` and ``httpd`` where it named ``httpd``. Only the two axes
    the example set are taken back: ``running`` and ``enabled``.
    """
    yield op(
        systemd.service,
        name="Stop and disable the Apache unit",
        service=web_server_unit(host),
        running=False,
        enabled=False,
        sudo=True,
        when=is_systemd,
    )


def remove_dropin(host: Host) -> Generator[OperationRequest]:
    """Delete the ``httpd`` override ``systemd_dropin.py`` installed.

    The drop-in example is branch-free -- it names ``httpd`` on every host -- so
    this does too, reusing its ``UNIT``/``FILENAME``/``DROPIN_CONTENT``
    constants. ``content`` is a required argument even for a removal, and the
    operation only ever deletes the one file the three names identify.
    """
    yield op(
        systemd.dropin,
        name=f"Remove the {UNIT} drop-in",
        unit=UNIT,
        filename=FILENAME,
        content=DROPIN_CONTENT,
        present=False,
        sudo=True,
        when=is_systemd,
    )


# The barriers, in the order the teardown walks them: the unit's runtime and
# boot state back down while its fragments are still installed, then the
# override the directory wrote.
BARRIERS: tuple[tuple[str, Deploy], ...] = (
    ("units down", stop_units),
    ("drop-in gone", remove_dropin),
)


async def deprovision_systemd(inventory: list[dict[str, Any]]) -> None:
    """Tear the directory's unit state back down on every systemd host.

    Same error contract as the directory's examples: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing systemctl. A host the ``when`` guards skip is
    a no-op, not an error.
    """
    if not inventory:
        return
    for _label, deploy in BARRIERS:
        await run(inventory, deploy)


async def main() -> None:
    try:
        inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    # The same static decision the barriers' ``when`` guards make, so the
    # headline names the hosts the teardown can actually reach.
    hosts = [entry["host"] for entry in inventory if entry.get("family") != "Alpine"]
    if not hosts:
        print("\n== No systemd host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning systemd unit state on: {', '.join(hosts)} ==")
    try:
        await deprovision_systemd(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Apache unit stopped and disabled, drop-in removed; port 80 is free ==")


if __name__ == "__main__":
    asyncio.run(main())
