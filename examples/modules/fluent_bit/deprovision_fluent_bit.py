# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Fluent Bit after the fluent_bit directory's examples.

This is a *usage* example, not part of the library. The directory's examples
install the ``fluent-bit`` package (apt, dnf or apk -- issue #107's
``fluent-bit`` residue came from the dnf host), start and enable its service,
overwrite the package-owned ``/etc/fluent-bit/fluent-bit.conf`` through
``fluent_bit.configure``, and ``fluent_bit_pipeline_include.py`` writes
``/etc/fluent-bit/conf.d/inputs-auth.conf``. Reversal is shell-equivalent to::

    sudo systemctl stop fluent-bit && sudo systemctl disable fluent-bit   # or rc-service
    sudo rm -f /etc/fluent-bit/conf.d/inputs-auth.conf
    sudo apt-get purge -y fluent-bit   # Ubuntu
    sudo dnf -y remove fluent-bit      # RedHat
    doas apk del fluent-bit            # Alpine (a stock image ships no sudo)
    sudo rm /etc/apt/sources.list.d/fluentbit.sources  # Ubuntu, with its keyring

One branch-free deploy runs the three barriers in order, every request
fact-gated so a host where the examples never landed -- or a teardown re-run
-- sends no command. First ``fluent_bit.service`` down-and-disables the unit
while its file still exists (the operation picks ``systemctl`` or
``rc-service`` from the host's init system, so all three families are safe).
Then one ``files.file`` with ``present=False`` deletes the pipeline include,
which is example payload, not package payload. Last ``fluent_bit.install``
with ``present=False`` removes the package through the host's own manager --
the package owns ``/etc/fluent-bit/fluent-bit.conf`` and ``parsers.conf``
beside it, so the overwritten main config goes with it and needs no separate
request. Every request is elevated, like the examples it reverses -- and with
the family's own escalator, because a stock Alpine image ships no ``sudo`` at
all, only a passwordless ``doas``: the sudo-only spelling that works on Ubuntu
and RedHat cannot elevate there (issue #123).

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
from provision_fluent_bit import APT_REPO_FILENAME, REPO_KEY_URL

# The include fragment fluent_bit_pipeline_include.py installs, repeated here
# as a teardown input (the example keeps the path inline, with no module
# constant to share).
FLUENT_INCLUDE_PATH = "/etc/fluent-bit/conf.d/inputs-auth.conf"

# The escalation tool per OS family, exactly as the directory's examples spell
# it (``fluent_bit_install.py``, ``fluent_bit_pipeline_include.py``): the main
# teardown carries no ``when`` guard -- every family runs the examples this
# reverses -- so the elevation has to follow the host instead.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def teardown_fluent_bit(host: Host) -> Generator[OperationRequest]:
    """Stop the service, delete the include fragment, remove the package.

    The order matters: the unit must be down before its package disappears,
    and the fragment is named while the directory that holds it still does.
    """
    yield op(
        fluent_bit.service,
        name="Stop and disable Fluent Bit",
        service="fluent-bit",
        running=False,
        enabled=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.file,
        name=f"Remove {FLUENT_INCLUDE_PATH}",
        path=FLUENT_INCLUDE_PATH,
        present=False,
        **privilege_kwargs(host.family),
    )
    yield op(
        fluent_bit.install,
        name="Remove Fluent Bit",
        present=False,
        **privilege_kwargs(host.family),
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
    """Run the teardown over every inventory family.

    Same error contract as the directory's examples: typed
    ``HostConnectionError`` / ``PrivilegeError`` / ``CommandError``; no family
    table for the main deploy, because every family runs the examples this
    reverses. Only the repository pass is family-scoped -- the vendor source
    exists on Ubuntu, where ``provision_fluent_bit`` added it.
    """
    if not inventory:
        return
    await run(inventory, teardown_fluent_bit)
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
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

    if not inventory:
        print("\n== No host in the inventory; nothing to deprovision ==")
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
