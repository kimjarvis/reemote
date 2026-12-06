# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the actions directory's host state after the directory sweep.

This is a *usage* example, not part of the library. ``examples/actions`` is the
tree that shows actions sitting between deploys, and two of its scripts still
leave host state behind when the sweep walks past them:
``deploy_action_deploy.py`` installs the ``nginx`` RPM and stages a config at
``/tmp/nginx.conf`` to hand to a later ``Shell`` action, and
``action_script.py`` stages ``/tmp/reemote-script-demo.sh`` for
``server.script``. Seen from the next directory, the install is issue #107's class
A residue: a web server package -- and, once a later directory's handler has
started it, a server holding port ``80``::

    sudo systemctl stop nginx && sudo systemctl disable nginx
    rm /tmp/nginx.conf /tmp/reemote-script-demo.sh
    sudo dnf -y remove nginx nginx-core nginx-filesystem

Three barriers, in reverse dependency order, each one fact-gated, so a host the
directory never wrote to (an Ubuntu or Alpine entry, whose ``when`` guard skipped
every request) sends nothing and a re-run converges clean. The unit goes down
first: this directory never *starts* anything -- ``deploy_action_deploy`` only
installs the package -- but the invariant is that no directory hands the next one
a bound ``:80``, and the RPM removal must not race a running daemon either. Then
the two staged files, which are the login user's own and so need no escalation.
Then the package transaction.

Two things are deliberately *not* reversed. ``action_in_deploy_guard.py`` names an
``htop`` install, but it is the guard demonstration: the in-deploy action raises
during prepare, before any transport opens, so the request is never applied and
there is nothing to hand back. And ``nginx-core``/``nginx-filesystem`` are named
alongside ``nginx`` because the transaction the example ran pulled them in --
``dnf history info 2`` on the demo host lists those three plus
``almalinux-logos-httpd`` -- and removing only the metapackage the example names
leaves the daemon RPM behind, which is exactly what the December sweep residue
showed. ``almalinux-logos-httpd`` needs no name of its own: dnf drops it as an
unused dependency of the transaction.

The module is runnable on its own::

    uv run python examples/actions/deprovision_actions.py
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
    dnf,
    files,
    op,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from action_script import STAGED_SCRIPT
from deploy_action_deploy import STAGED_CONF, is_redhat

# The repository inventory, resolved from this file so the script runs from any
# working directory. Read inside :func:`main` rather than at import, so that
# importing the module touches no host state at all.
INVENTORY_PATH = _HERE.parents[1] / "inventory.json"

# The unit ``deploy_action_deploy``'s install makes possible, and the name a later
# directory's restart handler starts it under.
WEB_UNIT = "nginx"

# The RPMs the directory's one install transaction put on the box -- see the
# module docstring. A name the host never had is a fact-gated no-op, so the union
# needs no major-version probe.
INSTALLED_PACKAGES = ("nginx", "nginx-core", "nginx-filesystem")

# A teardown barrier: the same shape the directory's deploys have.
Deploy = Callable[[Host], Generator[OperationRequest]]


def stop_web_unit(host: Host) -> Generator[OperationRequest]:
    """Take the ``nginx`` unit down and off boot, on the family that got it.

    The mirror of ``deprovision_systemd``'s stop pass: the same
    ``systemd.service`` operation, the two axes set back to ``False``. The
    request rides the sibling example's own ``is_redhat`` guard, so it is the
    same host the install could ever have reached, and it is fact-gated -- an
    absent unit reads as inactive and not-enabled and sends nothing.
    """
    yield op(
        systemd.service,
        name="Stop and disable nginx",
        service=WEB_UNIT,
        running=False,
        enabled=False,
        sudo=True,
        when=is_redhat,
    )


def remove_staged_files(host: Host) -> Generator[OperationRequest]:
    """Delete the two files the directory's ``files.put`` requests staged.

    Both paths come from the examples that wrote them, so the teardown cannot
    drift from the transfer. Neither is elevated: ``/tmp`` is where
    ``deploy_action_deploy`` puts its payload precisely because the unprivileged
    ``scp`` of ``files.put`` can write it as the login user, and the same holds
    for ``action_script``'s script.
    """
    for path in (STAGED_CONF, STAGED_SCRIPT):
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
            when=is_redhat,
        )


def remove_packages(host: Host) -> Generator[OperationRequest]:
    """Hand the ``nginx`` install back with the family's own manager."""
    yield op(
        dnf.packages,
        name="Remove nginx",
        packages=INSTALLED_PACKAGES,
        present=False,
        sudo=True,
        when=is_redhat,
    )


# The barriers, in the order the teardown walks them: the daemon down while its
# package is still installed, then the files the transfers staged, then the
# transaction the directory ran.
BARRIERS: tuple[tuple[str, Deploy], ...] = (
    ("unit down", stop_web_unit),
    ("staged files gone", remove_staged_files),
    ("package removed", remove_packages),
)


async def deprovision_actions(inventory: list[dict[str, Any]]) -> None:
    """Tear the directory's state back down on every host it could have reached.

    Same error contract as the directory's examples: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing systemctl or transaction. A host the ``when``
    guards skip is a no-op, not an error.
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
    hosts = [entry["host"] for entry in inventory if entry.get("family") == "RedHat"]
    if not hosts:
        print("\n== No RedHat host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning the actions directory on: {', '.join(hosts)} ==")
    try:
        await deprovision_actions(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== nginx stopped and removed, staged /tmp files gone; port 80 is free ==")


if __name__ == "__main__":
    asyncio.run(main())
