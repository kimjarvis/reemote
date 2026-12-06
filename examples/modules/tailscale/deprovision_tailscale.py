# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Tailscale on the demo hosts after the tailscale examples have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_tailscale.py``: it reverses exactly the actions that helper
performs, returning a host to the state it had before provisioning. The live
sweep calls it once per host after every script in
``examples/modules/tailscale/`` has finished; no tailscale example imports or
awaits it.

Deprovisioning is the reemote equivalent of::

    # Ubuntu and RedHat
    sudo systemctl disable --now tailscaled
    sudo apt-get purge -y tailscale          # Ubuntu; dnf remove -y on RedHat
    sudo rm /etc/apt/sources.list.d/tailscale-stable.sources /etc/apt/keyrings/tailscale-stable.asc
    sudo apt-get update                      # so the index matches the removal
    # RedHat instead: sudo rm /etc/yum.repos.d/tailscale-stable.repo

    # Alpine
    doas rc-service tailscale stop && doas rc-update del tailscale default
    doas apk del tailscale

    sudo rm -rf /var/lib/tailscale           # the daemon's state directory
    sudo rm -rf /var/run/tailscale           # the socket directory

Each family's leg stops the daemon first (``systemd.service`` /
``openrc.service`` with ``running=False, enabled=False``, both idempotent on
the unit facts -- a host whose package was already gone plans no change and
sends nothing), then removes the package, then the repository file. Purging
the deb takes its config with the binary; the apt leg rides that purge with
``apt.packages(present=False, purge=True)``. The repository removals are the
mirror images of the provisioning writes: ``apt.sources_file`` with
``present=False`` deletes the deb822 file and, because a URL ``signed_by`` is
passed again -- the removal path derives the keyring name from the filename
alone and fetches nothing -- the managed keyring beside it, with
``update_cache=True`` refreshing the index afterwards; ``dnf.repo`` with
``present=False`` deletes the ``.repo``.

The state cleanup rides last, because the daemon's state is not package
payload: ``tailscaled`` creates ``/var/lib/tailscale`` on first start, and
that directory holds the node identity -- a host that was part of a tailnet
before provisioning loses it here, which is exactly the reversal the sweep
asks for. Every command carries its own ``sh -c`` so the compound body lands
inside one escalation, and the whole step guards on directory existence, so a
host that never ran the daemon sends nothing but the ``rm -f`` of the Alpine
log file (a no-op under ``-f``). The escalator is the provisioning one
spelled back: ``sudo`` on the two sudo families, passwordless ``doas`` on
Alpine, which ships no sudo.

The module is runnable on its own::

    uv run python examples/modules/tailscale/deprovision_tailscale.py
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
from provision_tailscale import (
    APT_REPO_FILENAME,
    APT_REPO_URI,
    DNF_REPO_ID,
    OPENRC_UNIT,
    SYSTEMD_UNIT,
    TAILSCALE_PACKAGES,
)

# The escalation tool per OS family, the provisioning table spelled back: the
# teardown shells touch root-owned state, so they ride the family's own word --
# sudo on the two sudo families, passwordless doas on Alpine.
_ESCALATED_FAMILIES = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The daemon's own trees, which no package owns: the state directory (node
# identity included) and the socket directory under ``/run``. The test keeps a
# host that never ran ``tailscaled`` a silent no-op; ``rm -f`` of the Alpine
# init script's log file needs no guard.
STATE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/tailscale ]; then rm -rf /var/lib/tailscale; fi; "
    "if [ -d /var/run/tailscale ]; then rm -rf /var/run/tailscale; fi; "
    "rm -f /var/log/tailscaled.log'"
)


def stop_tailscaled(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the systemd ``tailscaled`` unit (Ubuntu, RedHat).

    One branch-free request; ``systemd.service`` reads the unit facts first, so
    a host whose daemon is already down (or whose package is already gone)
    plans no change. Root owns the unit files, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Stop the Tailscale daemon",
        service=SYSTEMD_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )


def stop_tailscale_openrc(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the Alpine ``tailscale`` OpenRC service.

    The Alpine half of the same step, spelled against the OpenRC words:
    ``rc-service tailscale stop`` only when ``OpenrcServices`` says started,
    ``rc-update del`` only when ``OpenrcEnabled`` says enabled. Elevated with
    ``doas`` because stock Alpine ships no ``sudo``.
    """
    yield op(
        openrc.service,
        name="Stop the Tailscale daemon",
        service=OPENRC_UNIT,
        running=False,
        enabled=False,
        doas=True,
    )


def remove_tailscale_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the tailscale deb with ``apt.packages``.

    ``present=False`` and ``purge=True`` so the package's config tree goes with
    the binary; idempotent on ``AptPackages``, so a host that never carried the
    deb sends nothing. The dpkg database is root-owned, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Remove tailscale",
        packages=TAILSCALE_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_tailscale_repo_apt(host: Host) -> Generator[OperationRequest]:
    """Remove the Tailscale deb822 file and its managed keyring.

    The mirror of the provisioning ``apt.sources_file`` write. With
    ``present=False`` the operation consults no key URL's content -- it derives
    the keyring path ``/etc/apt/keyrings/tailscale-stable.asc`` from the
    filename alone and removes each existing piece -- so the URL-valued
    ``signed_by`` here only selects the keyring-removal branch, and
    ``update_cache=True`` leaves the index refreshed without the vendor repo.
    """
    yield op(
        apt.sources_file,
        name="Remove the Tailscale repository",
        filename=APT_REPO_FILENAME,
        present=False,
        signed_by=APT_REPO_URI,
        update_cache=True,
        sudo=True,
    )


def remove_tailscale_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the tailscale RPM with ``dnf.packages``.

    Idempotent on the installed-packages fact; the rpm database is root-owned,
    hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Remove tailscale",
        packages=TAILSCALE_PACKAGES,
        present=False,
        sudo=True,
    )


def remove_tailscale_repo_dnf(host: Host) -> Generator[OperationRequest]:
    """Remove the Tailscale ``.repo`` file.

    The mirror of the provisioning ``dnf.repo`` write: idempotent on
    ``DnfRepoFile``, so a host with no such file plans no change. Needs no
    base URL -- ``present=False`` only derives the path from ``src`` -- and
    removing nothing more than the file leaves dnf's cached metadata to age
    out on its own.
    """
    yield op(
        dnf.repo,
        name="Remove the Tailscale repository",
        src=DNF_REPO_ID,
        present=False,
        sudo=True,
    )


def remove_tailscale_apk(host: Host) -> Generator[OperationRequest]:
    """Remove the tailscale apk with ``apk.packages``.

    Idempotent on ``ApkInstalledPackages``; the request is flagged ``doas=True``
    and the driver runs the passwordless ``doas -n apk del tailscale`` its doas
    config allows.
    """
    yield op(
        apk.packages,
        name="Remove tailscale",
        packages=TAILSCALE_PACKAGES,
        present=False,
        doas=True,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str, *, doas: bool) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    Elevated the way the family's provisioning was -- ``sudo`` by default,
    ``doas`` when flagged -- because the cleanup removes root-owned state. The
    command carries its own ``sh -c`` so the compound body lands inside one
    escalation. Fresh ``Host`` objects are built and closed here, mirroring the
    other deprovisioners; a non-zero exit raises ``CommandError`` naming the
    host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def deprovision_tailscale(inventory: list[dict[str, Any]]) -> None:
    """Stop the daemon, then remove package, repository and state per family.

    The mirror of ``provision_tailscale.provision_tailscale``: the inventory is
    grouped by the static ``family`` key, each family rides its own teardown
    deploys in order (service down, package out, repository out), and one
    guarded elevated shell removes the daemon's state trees with the family's
    own escalator. A family with no entry in the inventory is skipped and an
    unknown family is left alone entirely. Same error contract as the
    provisioner: ``HostConnectionError`` / ``PrivilegeError`` for unreachable
    hosts and rejected escalations, ``CommandError`` naming the host and
    command for a failing transaction or shell.
    """
    groups = {
        family: [entry for entry in inventory if entry.get("family") == family]
        for family in _ESCALATED_FAMILIES
    }

    ubuntu, redhat, alpine = groups["Ubuntu"], groups["RedHat"], groups["Alpine"]

    if ubuntu:
        await run(ubuntu, stop_tailscaled)
        await run(ubuntu, remove_tailscale_apt)
        await run(ubuntu, remove_tailscale_repo_apt)
    if redhat:
        await run(redhat, stop_tailscaled)
        await run(redhat, remove_tailscale_dnf)
        await run(redhat, remove_tailscale_repo_dnf)
    if alpine:
        await run(alpine, stop_tailscale_openrc)
        await run(alpine, remove_tailscale_apk)

    for family in ("Ubuntu", "RedHat"):
        entries = groups[family]
        if entries:
            await _run_shell(entries, STATE_CLEANUP_COMMAND, doas=False)
    if alpine:
        await _run_shell(alpine, STATE_CLEANUP_COMMAND, doas=True)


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
        if entry.get("family") in _ESCALATED_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning tailscale on: {', '.join(hosts)} ==")
    try:
        await deprovision_tailscale(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== tailscale removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
