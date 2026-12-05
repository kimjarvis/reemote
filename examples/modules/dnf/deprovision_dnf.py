# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision what the dnf directory's examples leave on a RedHat host.

This is a *usage* example, not part of the library. The scripts here carry no
``provision_*.py`` twin -- each one provisions inside its own deploy -- so this
is the directory's teardown, named against the residue section of issue #107::

    sudo dnf -y remove gpg-pubkey-621e9f35-*  # via dnf.key present=False
    sudo rm /etc/yum.repos.d/DockerCE.repo    # via dnf.repo present=False
    sudo dnf -y module reset postgresql       # only where modularity exists

Three artifacts, three reversals. ``dnf_repo.py`` writes the ``DockerCE`` repo
file through ``dnf.repo``, so the teardown is the same operation with
``present=False`` and the same ``src`` id -- idempotent on the ``DnfRepo``
fact, so a host without the file sends nothing. ``dnf_key.py`` imports the
Docker CE signing key, which lives on as the ``gpg-pubkey-<keyid>``
pseudo-package in the rpm database; the reversal is ``dnf.key`` with
``present=False`` and that short key id (the same ``621E9F35`` the import
gates on), rendered as the elevated ``rpm -e`` the operation's removal
direction defines. Both requests ride ``sudo=True`` against the root-owned rpm
database, and the deploy runs only on RedHat entries -- ``dnf`` is where these
facts live.

The third item is a state mark, not a file: ``dnf_module.py`` enables a
``postgresql`` stream on the Enterprise Linux 9 hosts that offer modularity
(Enterprise Linux 10's DNF5 has retired it and the example skips those hosts).
No operation resets a stream back to the unconfigured default -- ``dnf.module``
only enables and disables, and a disable would leave an explicit mark the host
did not have before -- so the reset rides one guarded elevated ``Shell``
action: ``dnf -q module list postgresql`` is itself the capability test (it
fails on EL10 exactly as the example's probe did, and succeeds on EL9 whether
or not anything is enabled), and ``dnf -y module reset postgresql`` is
idempotent over an unmarked module. Alpine and Ubuntu never see a request or a
command.

The module is runnable on its own::

    uv run python examples/modules/dnf/deprovision_dnf.py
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
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from dnf_repo import DOCKER_REPO

# The Docker key's short id -- the same gate ``dnf_key.py``'s import request
# carries, and the name its removal request would have used.
DOCKER_KEYID = "621E9F35"

# The module whose stream ``dnf_module.py`` enables on EL9, and the guarded
# reset: the ``module list`` half is the capability test (EL10's DNF5 fails
# it, so the host is never sent a module verb it would reject) and ``reset``
# over an unmarked stream changes nothing.
POSTGRESQL_MODULE = "postgresql"
MODULE_RESET_COMMAND = (
    f"sh -c 'if dnf -q module list {POSTGRESQL_MODULE} >/dev/null 2>&1; "
    f"then dnf -y module reset {POSTGRESQL_MODULE}; fi'"
)


def remove_dnf_artifacts(host: Host) -> Generator[OperationRequest]:
    """Drop the DockerCE repo file and the imported Docker key.

    Branch-free over the RedHat entries it runs on; both requests are
    fact-gated (``DnfRepo``, ``RpmGpgKeys``), so a host the sweep never
    touched -- or a teardown re-run -- sends nothing.
    """
    yield op(
        dnf.repo,
        name="Remove Docker CE repo",
        src=DOCKER_REPO["src"],
        present=False,
        sudo=True,
    )
    yield op(
        dnf.key,
        name="Remove the Docker GPG key",
        keyid=DOCKER_KEYID,
        present=False,
        sudo=True,
    )


async def deprovision_dnf(inventory: list[dict[str, Any]]) -> None:
    """Run the repo/key deploy and the module reset on the RedHat hosts.

    Same error contract as the directory's examples:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing rpm erase or
    module reset.
    """
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if not redhat:
        return

    await run(redhat, remove_dnf_artifacts)

    hosts = [Host.from_inventory(entry) for entry in redhat]
    try:
        results = await gather_action(
            hosts, Shell, command=MODULE_RESET_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, f"sudo {MODULE_RESET_COMMAND}", result["exit_status"], result["stderr"]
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

    hosts = [
        entry["host"] for entry in inventory if entry.get("family") == "RedHat"
    ]
    if not hosts:
        print("\n== No host in the 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning the dnf directory's residue on: {', '.join(hosts)} ==")
    try:
        await deprovision_dnf(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== dnf residue removed (host back to its pre-sweep state) ==")


if __name__ == "__main__":
    asyncio.run(main())
