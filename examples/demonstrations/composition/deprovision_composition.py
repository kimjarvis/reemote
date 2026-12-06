# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the composition directory's web-server state after its sweep.

This is a *usage* example, not part of the library. Two scripts in
``examples/demonstrations/composition`` leave a live web server behind.
``handler_restart.py`` installs ``nginx``, writes a comment-only drop-in under
``/etc/nginx/conf.d`` and -- because that write is one of the ``NOTIFYING`` request
names -- runs its restart handler, which *starts* the unit on a host where it was
only installed. ``two_deploy_split.py`` installs the same package and stages
``/tmp/nginx.conf``. That is issue #107's class A residue seen from this side, and
the December sweep proved it: ``nginx.service`` came up minutes after the install
transaction and was still holding ``:80`` long after the tree had moved on::

    sudo systemctl stop nginx && sudo systemctl disable nginx
    sudo rm /etc/nginx/conf.d/reemote-handler-demo.conf
    rm /tmp/nginx.conf
    sudo dnf -y remove nginx nginx-core nginx-filesystem

Four barriers, in reverse dependency order and each fact-gated, so a host the
directory never wrote to sends nothing and a re-run converges clean. The unit goes
down and off boot first -- while its package and drop-in are still in place, the
way ``deprovision_systemd`` orders its own stop pass. Then the drop-in
``files.install`` wrote, with the example's own ``CONF_DEST`` and ``STAGED_CONF``
reused so the teardown cannot drift from the writes: the drop-in is root-owned
(its install was elevated) and so needs an elevated removal, while the staged
``/tmp`` payload is the login user's own. Then the package transaction.
``almalinux-logos-httpd``, which the install pulled in beside
``nginx``/``nginx-core``/``nginx-filesystem``, needs no name of its own -- dnf
drops it as an unused dependency.

Everything else this directory installs is deliberately *not* reversed here, and
that is a documented gap rather than an oversight. The composed ``httpd`` installs
(``composed_baseline_dedupe``, ``composed_environments``,
``composed_per_host_roles``) stay: ``httpd-core`` is pinned by ``mod_ssl`` and
``httpd-filesystem`` by ``php-pear``, both of which later trees install, so taking
Apache out would drag dependents the sweep still needs -- the same
"leaves the package installed" reasoning as ``deprovision_systemd``. The tool
packages -- ``htop``/``iotop`` from ``composed_repo_ordering``, the
``strace``/``tcpdump``/``telnet``/``wget`` sets the per-host and environment
demos install -- are diagnostics the distribution ships in the same repositories
the modules tree reinstalls, and ``composed_patch_window`` runs a rolling
``dnf update`` the teardown cannot invert at all. The invariant this script
protects is the one that breaks other examples: no bound port ``80``.

The module is runnable on its own::

    uv run python examples/demonstrations/composition/deprovision_composition.py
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
from handler_restart import CONF_DEST, is_redhat
from two_deploy_split import STAGED_CONF

# The repository inventory, resolved from this file so the script runs from any
# working directory. Read inside :func:`main` rather than at import, so that
# importing the module touches no host state at all.
INVENTORY_PATH = _HERE.parents[2] / "inventory.json"

# The unit ``handler_restart``'s handler brings up -- the plain systemd name, which
# is what the example hands ``restart_handler``.
WEB_UNIT = "nginx"

# The install union of the directory's two nginx transactions, as on the demo
# host: the metapackage plus the two RPMs it depends on. Naming the metapackage
# alone leaves the daemon installed, which is what the December residue was.
INSTALLED_PACKAGES = ("nginx", "nginx-core", "nginx-filesystem")

# A teardown barrier: the same shape the directory's deploys have.
Deploy = Callable[[Host], Generator[OperationRequest]]


def stop_web_unit(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the unit the restart handler started.

    The mirror of the handler's own ``systemd.service`` request with both axes set
    back to ``False``, guarded by the sibling example's ``is_redhat`` predicate --
    the same host the handler could ever have visited. Fact-gated: an absent unit
    reads as inactive and not-enabled, so a host the directory never reached sends
    nothing.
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


def remove_demo_config(host: Host) -> Generator[OperationRequest]:
    """Delete the ``/etc/nginx/conf.d`` drop-in the handler demonstration wrote.

    ``files.file`` with ``present=False`` is the inverse of the directory's
    ``files.install`` request; the path is the example's own ``CONF_DEST`` so the
    two can never disagree, and the write was elevated, so the removal is too.
    """
    yield op(
        files.file,
        name=f"Remove {CONF_DEST}",
        path=CONF_DEST,
        present=False,
        sudo=True,
        when=is_redhat,
    )


def remove_staged_file(host: Host) -> Generator[OperationRequest]:
    """Delete the ``/tmp`` payload ``two_deploy_split`` staged with ``files.put``."""
    yield op(
        files.file,
        name=f"Remove {STAGED_CONF}",
        path=STAGED_CONF,
        present=False,
        when=is_redhat,
    )


def remove_packages(host: Host) -> Generator[OperationRequest]:
    """Hand the ``nginx`` install back, after the unit and its files are gone."""
    yield op(
        dnf.packages,
        name="Remove nginx",
        packages=INSTALLED_PACKAGES,
        present=False,
        sudo=True,
        when=is_redhat,
    )


# The barriers, in the order the teardown walks them: the daemon down while its
# package is still installed, then the config the handler demo wrote, then the
# staged payload, then the transaction.
BARRIERS: tuple[tuple[str, Deploy], ...] = (
    ("unit down", stop_web_unit),
    ("drop-in gone", remove_demo_config),
    ("staged file gone", remove_staged_file),
    ("package removed", remove_packages),
)


async def deprovision_composition(inventory: list[dict[str, Any]]) -> None:
    """Tear the directory's web-server state back down on every host it reached.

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

    print(f"== Deprovisioning the composition directory on: {', '.join(hosts)} ==")
    try:
        await deprovision_composition(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== nginx stopped and removed, demo drop-in gone; port 80 is free ==")


if __name__ == "__main__":
    asyncio.run(main())
