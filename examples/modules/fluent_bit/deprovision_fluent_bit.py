# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Fluent Bit after the fluent_bit directory's examples.

This is a *usage* example, not part of the library. The directory's examples
install the ``fluent-bit`` package (apt or dnf -- issue #107's
``fluent-bit`` residue came from the dnf host), start and enable its service,
overwrite the package-owned ``/etc/fluent-bit/fluent-bit.conf`` through
``fluent_bit.configure``, and ``fluent_bit_pipeline_include.py`` writes
``/etc/fluent-bit/conf.d/inputs-auth.conf``. Reversal is shell-equivalent to::

    sudo systemctl stop fluent-bit && sudo systemctl disable fluent-bit   # systemd
    sudo rm -f /etc/fluent-bit/conf.d/inputs-auth.conf
    sudo apt-get purge -y fluent-bit   # Ubuntu
    sudo dnf -y remove fluent-bit      # RedHat
    sudo rm /etc/apt/sources.list.d/fluentbit.sources  # Ubuntu, with its keyring

One branch-free deploy runs the three barriers in order, every request
fact-gated so a host where the examples never landed -- or a teardown re-run
-- sends no command. First ``fluent_bit.service`` down-and-disables the unit
while its file still exists (the operation picks ``systemctl`` or
``rc-service`` from the host's init system, and both families in scope are
systemd).
Then one ``files.file`` with ``present=False`` deletes the pipeline include,
which is example payload, not package payload. Last ``fluent_bit.install``
with ``present=False`` removes the package through the host's own manager --
the package owns ``/etc/fluent-bit/fluent-bit.conf`` and ``parsers.conf``
beside it, so the overwritten main config goes with it and needs no separate
request. Every request is flagged ``sudo=True``, like the examples it reverses:
both families in scope escalate through ``sudo``. Alpine is never contacted here,
because it is never contacted by the provisioner either -- no ``Alpine`` entry in
:data:`PROVISIONERS`, none in this teardown's roster.

The Ubuntu package came from the vendor's own APT repository, so a second,
Ubuntu-only pass reverses ``provision_fluent_bit.py``'s leading request: one
``apt.sources_file`` with ``present=False`` removes the deb822 file and, because
the provisioner named the key as a URL, the managed keyring beside it too.
Leaving that file behind is how issue #107's cascade started -- an enabled
repository whose metadata later stops resolving fails every subsequent
transaction on the host. The EPEL release package the RedHat leg installs is
deliberately *not* removed: it is the distribution's own repository
configuration, not this directory's payload, and other examples need it.

The module is runnable on its own::

    uv run python examples/modules/fluent_bit/deprovision_fluent_bit.py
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
    apt,
    files,
    fluent_bit,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fluent_bit import APT_REPO_FILENAME, PROVISIONERS, REPO_KEY_URL

# The include fragment fluent_bit_pipeline_include.py installs, repeated here
# as a teardown input (the example keeps the path inline, with no module
# constant to share).
FLUENT_INCLUDE_PATH = "/etc/fluent-bit/conf.d/inputs-auth.conf"


def teardown_fluent_bit(host: Host) -> Generator[OperationRequest]:
    """Stop the service, delete the include fragment, remove the package.

    The order matters: the unit must be down before its package disappears,
    and the fragment is named while the directory that holds it still does.
    Every step writes root-owned state and both families in the caller's roster
    escalate through ``sudo``.
    """
    yield op(
        fluent_bit.service,
        name="Stop and disable Fluent Bit",
        service="fluent-bit",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {FLUENT_INCLUDE_PATH}",
        path=FLUENT_INCLUDE_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        fluent_bit.install,
        name="Remove Fluent Bit",
        present=False,
        sudo=True,
    )


def teardown_fluent_bit_ubuntu_repo(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: remove the vendor repository and the keyring installed with it.

    One request reverses both files the provisioner wrote: ``apt.sources_file``
    with ``present=False`` is idempotent on the same ``AptSourcesFile`` content
    fact the writer rode, and handing it the provisioner's ``signed_by`` URL makes
    it remove the managed ``/etc/apt/keyrings/<filename>.asc`` (and ``.gpg``)
    keyring too -- each existence-gated, and nothing fetched on this path.
    ``update_cache=True`` refreshes the index after the removal, so the host keeps
    no cached listing for a repository that is gone. Plain ``sudo=True`` is
    correct here and needs no ``privilege_kwargs``: the caller filters the
    inventory to the ``"Ubuntu"`` family before this deploy ever runs.
    """
    yield op(
        apt.sources_file,
        name="Remove the Fluent Bit repository",
        filename=APT_REPO_FILENAME,
        signed_by=REPO_KEY_URL,
        present=False,
        update_cache=True,
        sudo=True,
    )


async def deprovision_fluent_bit(inventory: list[dict[str, Any]]) -> None:
    """Run the teardown over the inventory's Ubuntu and RedHat hosts.

    Same error contract as the directory's examples: typed
    ``HostConnectionError`` / ``PrivilegeError`` / ``CommandError``. The roster is
    filtered to :data:`PROVISIONERS`' families first -- an Alpine host was never
    provisioned, so it has no package, unit or fragment of this directory's to
    remove, and contacting it would be an elevation round trip for nothing. Only
    the repository pass is narrower still -- the vendor source exists on Ubuntu,
    where ``provision_fluent_bit`` added it.
    """
    supported = [entry for entry in inventory if entry.get("family") in PROVISIONERS]
    if not supported:
        return
    await run(supported, teardown_fluent_bit)
    ubuntu = [entry for entry in supported if entry.get("family") == "Ubuntu"]
    if ubuntu:
        await run(ubuntu, teardown_fluent_bit_ubuntu_repo)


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

    if not [entry for entry in inventory if entry.get("family") in PROVISIONERS]:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision =="
        )
        return

    print(
        "== Deprovisioning the fluent_bit directory's residue "
        "(deprovision_fluent_bit.py) =="
    )
    try:
        await deprovision_fluent_bit(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== fluent-bit removed (host back to its pre-sweep state) ==")


if __name__ == "__main__":
    asyncio.run(main())
