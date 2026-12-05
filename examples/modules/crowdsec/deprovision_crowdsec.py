# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision CrowdSec on the demo hosts after the crowdsec examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_crowdsec.py``, reversing its three kinds of change in the order
that order of removal demands::

    sudo systemctl disable --now crowdsec               # the unit bring-up
    sudo apt-get purge -y crowdsec                      # Ubuntu install
    sudo rm /etc/apt/sources.list.d/crowdsec-crowdsec.* # the deb822 repo file
    sudo rm /etc/apt/keyrings/crowdsec-crowdsec.asc     # the signed_by keyring
    sudo dnf -y remove crowdsec                         # RedHat install
    sudo rm /etc/yum.repos.d/crowdsec_crowdsec.repo     # the RPM repo file

That is exactly what issue #107's residue section asks for: the
``crowdsec_crowdsec`` repo file is listed there, and it can only go with (or
after) the package that needs no further signature checks, while the unit has
to be down before its package is. Each family's deploy therefore yields, in
order: one ``systemd.service`` request (``running=False``, ``enabled=False``,
fact-gated on the unit state), one ``*.packages`` request with ``present=False``
(``purge=True`` on apt), and the family's repository reversal --
``apt.sources_file`` with ``present=False`` for the deb822 file plus a
``files.file`` request for the ``signed_by`` keyring the sources op installed
beside it (keyrings are not the sources file's own payload), and
``dnf.repo(present=False)`` on RedHat, which removes the whole
``.repo`` file dnf built during the transaction. Alpine has no entry, because
the provisioner has none either.

The module is runnable on its own::

    uv run python examples/modules/crowdsec/deprovision_crowdsec.py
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
    apt,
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
from provision_crowdsec import (
    APT_REPO_FILENAME,
    CROWDSEC_PACKAGES,
    DNF_REPO_ID,
    SERVICE_NAME,
)

# Where apt.sources_file's relative ``signed_by`` name landed: a bare keyring
# name resolves under /etc/apt/keyrings (see the operation's dest handling),
# so the URL key became <filename>.asc there. Not sources-file payload, so the
# teardown removes it as its own files.file request.
APT_KEYRING_PATH = f"/etc/apt/keyrings/{APT_REPO_FILENAME}.asc"


def stop_crowdsec(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the unit the bring-up enabled (fact-gated)."""
    yield op(
        systemd.service,
        name="Stop and disable CrowdSec",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_crowdsec_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the deb, then drop the repo file and its keyring.

    Three ordered requests in one deploy: package removal first (the unit is
    already down from the previous barrier), then the deb822 sources file via
    ``apt.sources_file`` with ``present=False`` -- idempotent on the same
    content fact the writer rode -- then the keyring ``signed_by`` installed.
    All elevated; each is a no-op on a host that never provisioned.
    """
    yield op(
        apt.packages,
        name="Remove crowdsec",
        packages=CROWDSEC_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )
    yield op(
        apt.sources_file,
        name="Remove the CrowdSec repository",
        filename=APT_REPO_FILENAME,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the CrowdSec keyring",
        path=APT_KEYRING_PATH,
        present=False,
        sudo=True,
    )


def remove_crowdsec_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the RPM, then the repo file ``dnf.repo`` wrote."""
    yield op(
        dnf.packages,
        name="Remove crowdsec",
        packages=CROWDSEC_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Remove the CrowdSec repository",
        src=DNF_REPO_ID,
        present=False,
        sudo=True,
    )


# Family teardown deploys, keyed like provision_crowdsec's table. The service
# stop runs first over both families as its own barrier, mirroring how the
# provisioner ran the start as its own second deploy.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_crowdsec_apt,
    "RedHat": remove_crowdsec_dnf,
}


async def deprovision_crowdsec(inventory: list[dict[str, Any]]) -> None:
    """Tear CrowdSec down on every supported inventory host.

    The mirror of ``provision_crowdsec``: take the unit down first (its facts
    describe the installed unit, so it runs as its own pass), then each
    family's package-and-repository deploy; unknown families are never
    contacted. Same error contract: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError``
    naming the host for a failing transaction.
    """
    supported = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if supported:
        await run(supported, stop_crowdsec)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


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

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning crowdsec on: {', '.join(hosts)} ==")
    try:
        await deprovision_crowdsec(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== crowdsec removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
