# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install pam-u2f with ``pam_u2f.install_pam_u2f``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``,
snapshots ``PamU2fInstalled`` (and the RedHat ``DnfPackages`` state) before
planning, and runs a branch-free deploy that asks the operation to install the
module only when absent. Every request carries ``when=is_supported`` (the
``Ubuntu`` and ``RedHat`` families the standalone provisioner serves) and
elevates with the family's own tool through ``privilege_kwargs(host.family)``.

The operation selects apt-get, dnf or apk on the target; this example only runs
on Ubuntu and RedHat, so its hosts use the apt-get or dnf branch. On Ubuntu it
receives ``libpam-u2f`` and ``pamu2fcfg``; the RedHat branch installs
``epel-release`` and ``pam-u2f`` (the standalone ``provision_pam_u2f.py``
installs both ``pam-u2f`` and ``pamu2fcfg`` so manual enrollment works too).
The operation is idempotent on the installed-module fact, so on a host
provisioned by the helper the plan reports no change.

This example assumes pam-u2f is already provisioned on its hosts: run the
standalone ``provision_pam_u2f.py --inventory inventory.json --present True``
first. It does not call the provisioner itself. The restore pass runs from a
``finally`` after the apply attempt: it removes the packages only on hosts
where the module was absent before the demo, and on RedHat removes
``epel-release`` too only when the pre-demo ``DnfPackages`` read found no
installed package whose name starts with ``epel-release`` (AlmaLinux 10
altarch preinstalls ``epel-release-almalinux-altarch``). A host that already
had the module keeps everything it had.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_install.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    DnfPackages,
    Host,
    InventoryError,
    OperationRequest,
    PamU2fInstalled,
    apt,
    dnf,
    op,
    pam_u2f,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pam_u2f`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_example_common import gather_values, is_supported, run_example
from provision_pam_u2f import (
    epel_release_installed,
    inventory_parser,
    privilege_kwargs,
)

# The packages each family's package manager installs and the cleanup removes.
# The RedHat list matches the provisioner's pair so a host left clean matches
# its pre-provision state.
UBUNTU_PACKAGES = ("libpam-u2f", "pamu2fcfg")
REDHAT_PACKAGES = ("pam-u2f", "pamu2fcfg")
EPEL_PACKAGES = ("epel-release",)

# Per-host pre-demo snapshots filled by ``main``. ``restore_deploy`` reads only
# these static snapshots, so its two phases agree, and offline they are empty
# -- the restore then removes the packages on the Ubuntu stand-in host.
ORIGINAL_INSTALLED: dict[str, bool] = {}
ORIGINAL_EPEL: dict[str, bool] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ask ``install_pam_u2f`` to install the module when absent."""
    yield op(
        pam_u2f.install_pam_u2f,
        name="Install pam-u2f",
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove the packages the demo installed, restoring the pre-demo state.

    Branches only on the snapshots ``main`` captured before planning. A host
    that already had ``pam_u2f.so`` keeps its packages; a host where the module
    was absent has the packages removed, and on RedHat has ``epel-release``
    removed as well only when the pre-demo ``DnfPackages`` read found no
    installed package whose name starts with ``epel-release``.
    """
    if not is_supported(host):
        return
    if ORIGINAL_INSTALLED.get(host.name, False):
        return
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove pam-u2f packages",
            packages=UBUNTU_PACKAGES,
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
        return
    if host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Remove pam-u2f packages",
            packages=REDHAT_PACKAGES,
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
        if ORIGINAL_EPEL.get(host.name, False) is not True:
            yield op(
                dnf.packages,
                name="Remove the pam-u2f provisioning EPEL repository",
                packages=EPEL_PACKAGES,
                present=False,
                when=is_supported,
                **privilege_kwargs(host.family),
            )


async def main(argv: list[str] | None = None) -> None:
    global ORIGINAL_INSTALLED, ORIGINAL_EPEL
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )
        if not any(is_supported(host) for host in all_hosts):
            print(
                "\n== No host in the 'Ubuntu' or 'RedHat' family; "
                "nothing to install =="
            )
            return

        ORIGINAL_INSTALLED = await gather_values(
            inventory, PamU2fInstalled, elevated=False
        )
        epel_facts = await gather_values(
            inventory, DnfPackages, elevated=False, families=("RedHat",)
        )
        ORIGINAL_EPEL = {
            name: epel_release_installed(
                str(package.get("name", "")) for package in packages
            )
            for name, packages in epel_facts.items()
        }
        summary: dict[str, dict[str, bool]] = {}
        for name, module_installed in ORIGINAL_INSTALLED.items():
            entry = {"module_installed": module_installed}
            if name in ORIGINAL_EPEL:
                entry["epel_installed"] = ORIGINAL_EPEL[name]
            summary[name] = entry
        print("\n== Original pam-u2f state (captured for the restore pass) ==")
        print(json.dumps(summary, indent=2, sort_keys=True))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
